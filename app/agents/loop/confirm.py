"""手账卡的确认和拒绝。只接收卡片编号和决定，对象与版本从服务端读取。"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import uuid

from sqlalchemy import text

from app.agents.loop.port import source_token
from app.journal.book import generate_book, latest_book_id
from app.services.pending_cards import merge_pending, read_pending
from app.services.plans import read_plan
from app.services.quests import save_material
from app.services.trips import TripError, bind_user

_LOCKS: dict[str, asyncio.Lock] = {}


def _lock_for(key: str) -> asyncio.Lock:
    lock = _LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[key] = lock
    return lock


def _db_lock_acquire(engine, key: str):
    conn = engine.connect()
    try:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_lock(CAST(hashtext(:key) AS bigint))"), {"key": key})
            conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


def _db_lock_release(conn, key: str) -> None:
    try:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_unlock(CAST(hashtext(:key) AS bigint))"), {"key": key})
            conn.commit()
    finally:
        conn.close()


def _source_state(runtime, owner_id, trip_id, quest_id: str) -> dict:
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        quest = conn.execute(
            text("SELECT id FROM app.quests WHERE id = :quest AND trip_id = :trip"),
            {"quest": quest_id, "trip": trip_id},
        ).first()
        if quest is None:
            return {"exists": False, "allowed": False, "version": "0", "note": ""}
        allowed = bool(
            conn.execute(
                text(
                    """
                    SELECT EXISTS (
                      SELECT 1 FROM app.quest_materials
                      WHERE quest_id = :quest AND revoked_at IS NULL AND allowed_for_journal
                    )
                    """
                ),
                {"quest": quest_id},
            ).scalar_one()
        )
        version = conn.execute(
            text(
                """
                SELECT COALESCE(MAX(version), 0) FROM app.journal_moments
                WHERE trip_id = :trip AND source_ref = :quest AND omitted = false
                """
            ),
            {"trip": trip_id, "quest": quest_id},
        ).scalar_one()
        note = conn.execute(
            text(
                """
                SELECT body FROM app.quest_materials
                WHERE quest_id = :quest AND revoked_at IS NULL
                ORDER BY created_at DESC LIMIT 1
                """
            ),
            {"quest": quest_id},
        ).scalar_one_or_none()
    return {
        "exists": True,
        "allowed": allowed,
        "version": source_token(str(int(version or 0)), str(note or ""), allowed),
        "note": str(note or ""),
    }


def _drop_card(runtime, owner_id, trip_id, pending: dict) -> None:
    before = dict(pending)
    after = dict(pending)
    after.pop("journal_card", None)
    after.pop("ask", None)
    after.pop("spoken", None)
    if not merge_pending(runtime, owner_id, trip_id, before, after):
        raise TripError(409, "PENDING_CHANGED")


def _check_version(card: dict, state: dict) -> bool:
    stored = next((str(item.get("version") or "") for item in card.get("sources") or [] if item.get("version")), "")
    return not stored or stored == state["version"]


async def decide_journal_card(runtime, owner_id, trip_id, card_id: str, decision: str, key: str) -> dict:
    if decision not in {"accept", "reject"}:
        raise TripError(422, "INVALID_INPUT")
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")
    lock_key = f"loop-journal:{runtime.environment}:{owner_id}:{trip_id}:{card_id}"
    async with _lock_for(lock_key):
        db_conn = await asyncio.to_thread(_db_lock_acquire, runtime.engine, lock_key)
        try:
            return await _decide_locked(runtime, owner_id, trip_id, card_id, decision, key)
        finally:
            await asyncio.to_thread(_db_lock_release, db_conn, lock_key)


async def _decide_locked(runtime, owner_id, trip_id, card_id: str, decision: str, key: str) -> dict:
    pending = read_pending(runtime, owner_id, trip_id) or {}
    before = deepcopy(pending)

    def save_card() -> None:
        nonlocal before
        if not merge_pending(runtime, owner_id, trip_id, before, pending):
            # Refresh the current cards. Do not auto-retry the side effects.
            raise TripError(409, "PENDING_CHANGED")
        before = deepcopy(pending)

    card = pending.get("journal_card") or {}
    if str(card.get("card_id") or "") != str(card_id):
        raise TripError(404, "NOT_FOUND")
    sources = card.get("sources") or []
    quest_id = str(sources[0].get("source") or "") if len(sources) == 1 else ""
    saved = card.get("decision") or {}
    if saved.get("key") == key:
        if saved.get("decision") != decision:
            raise TripError(409, "IDEMPOTENCY_MISMATCH")
        if decision == "accept":
            state = _source_state(runtime, owner_id, trip_id, quest_id) if quest_id else {"exists": False, "allowed": False}
            if not state["exists"] or not state["allowed"]:
                raise TripError(409, "SOURCE_CHANGED")
        return saved.get("result") or {"status": card.get("status")}
    if card.get("status") in {"accepted", "rejected"}:
        raise TripError(409, "ALREADY_DECIDED")
    if decision == "reject":
        card["status"] = "rejected"
        card.pop("book_failed", None)
        result = {"status": "rejected", "card_id": card_id, "text": "这张手账卡没有采用。"}
        card["decision"] = {"key": key, "decision": decision, "result": result}
        pending["journal_card"] = card
        pending.pop("ask", None)
        pending.pop("spoken", None)
        save_card()
        return result
    if len(sources) != 1:
        _drop_card(runtime, owner_id, trip_id, pending)
        raise TripError(409, "SOURCE_CHANGED")
    state = _source_state(runtime, owner_id, trip_id, quest_id)
    if card.get("grant_done") is not True:
        if state["exists"] and state["allowed"]:
            _drop_card(runtime, owner_id, trip_id, pending)
            raise TripError(409, "ALREADY_ALLOWED")
        if not state["exists"] or not state["note"] or not _check_version(card, state):
            _drop_card(runtime, owner_id, trip_id, pending)
            raise TripError(409, "SOURCE_CHANGED")
        before_book = latest_book_id(runtime, owner_id, trip_id)
        save_material(runtime, owner_id, uuid.UUID(quest_id), f"{key}-join", {"text": state["note"], "join_journal": True, "kind": "note"})
        after = _source_state(runtime, owner_id, trip_id, quest_id)
        if not after["allowed"]:
            raise TripError(503, "GRANT_FAILED")
        card["grant_done"] = True
        card["source_version"] = after["version"]
        if card.get("sources"):
            card["sources"][0]["version"] = after["version"]
        card["before_book"] = None if before_book is None else str(before_book)
        pending["journal_card"] = card
        save_card()
    else:
        if not state["exists"] or not state["allowed"] or not _check_version(card, state):
            _drop_card(runtime, owner_id, trip_id, pending)
            raise TripError(409, "SOURCE_CHANGED")
    try:
        built = await generate_book(runtime, owner_id, trip_id, f"{key}-book", {"text": "", "may_generate": True, "record_spoken": False})
    except TripError as exc:
        # 生成失败同样可能经过长时间等待；保存前重新看来源是否仍允许。
        state = _source_state(runtime, owner_id, trip_id, quest_id) if quest_id else {"exists": False, "allowed": False}
        if not state["exists"] or not state["allowed"] or not _check_version(card, state):
            _drop_card(runtime, owner_id, trip_id, pending)
            raise TripError(409, "SOURCE_CHANGED") from exc
        if card.get("grant_done") is True:
            current = read_pending(runtime, owner_id, trip_id) or {}
            current_card = current.get("journal_card") or {}
            if (
                str(current_card.get("card_id") or "") != str(card_id)
                or current_card.get("status") in {"accepted", "rejected"}
                or current_card.get("grant_done") is not True
            ):
                # 旧卡已被替换或已决定：不写回旧失败标记，也不重试授权/成书。
                raise TripError(409, "PENDING_CHANGED") from exc
            card["book_failed"] = {
                "code": exc.code,
                "retryable": bool(getattr(exc, "retryable", False)),
                "auto_retry": False,
                "recovery": "manual_retry",
                "message": "已加入素材，手账还没生成",
            }
            pending["journal_card"] = card
            pending.pop("ask", None)
            pending.pop("spoken", None)
            try:
                save_card()
            except TripError as conflict:
                if conflict.code == "PENDING_CHANGED":
                    raise conflict from exc
                raise
        raise
    # 生成成功也不能跳过等待期间的来源撤回或换卡。
    state = _source_state(runtime, owner_id, trip_id, quest_id)
    if not state["exists"] or not state["allowed"] or not _check_version(card, state):
        _drop_card(runtime, owner_id, trip_id, pending)
        raise TripError(409, "SOURCE_CHANGED")
    latest = latest_book_id(runtime, owner_id, trip_id)
    before_book = card.get("before_book")
    if before_book and str(latest) == str(before_book):
        raise TripError(503, "BOOK_NOT_CONFIRMED")
    journal_id = str(latest) if latest else built.get("journal_id")
    card.pop("book_failed", None)
    plan = read_plan(runtime.engine, owner_id, runtime.environment, trip_id) or {}
    result = {
        "status": "accepted",
        "card_id": card_id,
        "journal_id": journal_id,
        "revision": built.get("revision"),
        "plan_revision": plan.get("revision"),
        "previous_book": before_book,
        "text": "已加入指定来源并生成手账。",
    }
    card["status"] = "accepted"
    card["result"] = result
    card["decision"] = {"key": key, "decision": decision, "result": result}
    pending["journal_card"] = card
    pending.pop("ask", None)
    pending.pop("spoken", None)
    try:
        save_card()
    except TripError as exc:
        if exc.code != "PENDING_CHANGED":
            raise
        # 卡已被替换/决定：副作用已经落库，只重新读取当前卡并按真实成书身份返回，
        # 不把旧卡写回，也不再次授权或成书。
        refreshed = read_pending(runtime, owner_id, trip_id) or {}
        if not refreshed and not latest:
            raise
        return result
    return result
