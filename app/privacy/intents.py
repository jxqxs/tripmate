"""混合意图：改行程与做手账互不阻塞，共用一个 root_run_id。"""
import json  # 卡片摘要
import uuid  # 根任务编号

from sqlalchemy import text  # 手写 SQL

from app.agents.planner.service import create_proposal  # 只生成提案
from app.journal.service import create_journal, read_journal  # 基础手账
from app.services.plans import commit_decision, read_plan  # 拒绝提案
from app.services.trips import TripError, bind_user, request_hash  # 行级安全和幂等

INTENT_SCOPE = "intent.mixed"


def start_mixed(runtime, owner_id: uuid.UUID, key: str, body: dict) -> dict:
    """作用：并行生成行程提案和手账基础页，记入同一根任务。
    输入：runtime、owner_id、幂等键、body。
    输出：两张卡和 root_run_id。拒绝改计划不撤销手账。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")
    trip_id = body.get("trip_id")
    if not trip_id:
        raise TripError(422, "INVALID_INPUT")
    trip_id = uuid.UUID(str(trip_id))
    digest = request_hash({"trip_id": str(trip_id), "plan": body.get("plan") or {}, "journal": body.get("journal") or {}})
    replay = _replay(runtime, owner_id, key, digest)
    if replay is not None:
        return read_mixed(runtime, owner_id, replay)
    root_id = uuid.UUID(str(body["root_run_id"])) if body.get("root_run_id") else uuid.uuid4()
    plan_body = dict(body.get("plan") or {})
    proposal = create_proposal(runtime, owner_id, trip_id, f"{key}:plan", plan_body)
    journal_draft = dict(body.get("journal") or {})
    journal_draft.setdefault("template", "paper")
    journal_draft.setdefault("cancelled_places", ["旧塔"])
    journal = create_journal(runtime, owner_id, f"{key}:journal", journal_draft)
    payload = {
        "proposal_id": proposal.get("proposal_id"),
        "journal_id": journal["journal_id"],
        "preview_ref": proposal.get("preview_ref"),
        "base_revision": plan_body.get("base_revision"),
    }
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text(
                """
                INSERT INTO app.root_runs (
                  environment, id, owner_id, trip_id, proposal_id, journal_id, payload
                )
                VALUES (:environment, :id, :owner, :trip_id, :proposal_id, :journal_id, CAST(:payload AS jsonb))
                """
            ),
            {
                "environment": runtime.environment,
                "id": root_id,
                "owner": owner_id,
                "trip_id": trip_id,
                "proposal_id": uuid.UUID(str(proposal["proposal_id"])) if proposal.get("proposal_id") else None,
                "journal_id": uuid.UUID(journal["journal_id"]),
                "payload": json.dumps(payload, ensure_ascii=False),
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                VALUES (:environment, :id, :owner, :scope, :key, :hash, :ref)
                """
            ),
            {
                "environment": runtime.environment,
                "id": uuid.uuid4(),
                "owner": owner_id,
                "scope": INTENT_SCOPE,
                "key": key,
                "hash": digest,
                "ref": root_id,
            },
        )
    return read_mixed(runtime, owner_id, root_id)


def reject_plan(runtime, owner_id, root_id, key, match) -> dict:
    """作用：拒绝提案。手账不受影响。
    输入：runtime、owner_id、root_id、幂等键、If-Match。
    输出：根任务。
    """
    found = _load(runtime, owner_id, root_id)
    payload = found["payload"] if isinstance(found["payload"], dict) else json.loads(found["payload"])
    proposal_id = found["proposal_id"]
    if proposal_id is None:
        raise TripError(404, "NOT_FOUND")
    commit_decision(
        runtime,
        owner_id,
        proposal_id,
        key,
        "reject",
        int(payload.get("base_revision") or 1),
        payload.get("preview_ref") or "",
        match,
    )
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(text("UPDATE app.root_runs SET plan_decision = 'reject' WHERE id = :id"), {"id": root_id})
    return read_mixed(runtime, owner_id, root_id)


def disconnect(runtime, owner_id, root_id) -> dict:
    """作用：标记 SSE 断开。卡片仍可按根任务恢复。
    输入：runtime、owner_id、root_id。
    输出：根任务。
    """
    _load(runtime, owner_id, root_id)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(text("UPDATE app.root_runs SET disconnected = true WHERE id = :id"), {"id": root_id})
    return read_mixed(runtime, owner_id, root_id)


def read_mixed(runtime, owner_id, root_id) -> dict:
    """作用：恢复同一根任务下的行程卡和手账卡。
    输入：runtime、owner_id、root_id。
    输出：两张卡、副作用计数。
    """
    found = _load(runtime, owner_id, root_id)
    plan = read_plan(runtime.engine, owner_id, runtime.environment, found["trip_id"])
    journal = read_journal(runtime, owner_id, found["journal_id"])
    return {
        "root_run_id": str(found["id"]),
        "trip_id": str(found["trip_id"]),
        "disconnected": bool(found["disconnected"]),
        "plan_decision": found["plan_decision"],
        "plan": {
            "revision": None if plan is None else plan["revision"],
            "known_fen": None if plan is None else plan["known_fen"],
            "proposal_id": None if found["proposal_id"] is None else str(found["proposal_id"]),
        },
        "journal": {
            "journal_id": journal["journal_id"],
            "revision": journal["revision"],
            "level": journal["level"],
            "body": journal["body"],
        },
        "side_effects": {
            "art_calls": found["art_calls"],
            "award_count": found["award_count"],
            "reminder_count": found["reminder_count"],
        },
    }


def _load(runtime, owner_id, root_id) -> dict:
    """作用：读取根任务。看不见当 404。
    输入：runtime、owner_id、root_id。
    输出：行字典。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(text("SELECT * FROM app.root_runs WHERE id = :id"), {"id": root_id}).mappings().first()
    if row is None:
        raise TripError(404, "NOT_FOUND")
    return dict(row)


def _replay(runtime, owner_id, key, digest):
    """作用：混合意图重放。
    输入：runtime、owner_id、key、digest。
    输出：原 root_run_id 或空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        existing = conn.execute(
            text("SELECT result_ref, request_hash FROM app.idempotency WHERE scope = :scope AND key = :key"),
            {"scope": INTENT_SCOPE, "key": key},
        ).first()
    if existing is None:
        return None
    if existing[1] != digest:
        raise TripError(409, "IDEMPOTENCY_MISMATCH")
    return existing[0]
