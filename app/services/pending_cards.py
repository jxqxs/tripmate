"""同一轮待确认的行程卡和手账卡。按用户和旅行存放，确认前不落正式版本。"""
import json
from threading import RLock

from app.services.cache import redis_ready

TTL = 86400

# Keep edits to different cards independent. A changed field may be replaced only
# if its baseline matches. Do not hold a lock while generating a book or using SQL.
_LOCAL_GATE = RLock()
_MISSING = object()


def _decode(raw) -> dict:
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid pending state")
    return data


def _merge(before: dict, after: dict, current: dict) -> dict | None:
    dirty = {k for k in before.keys() | after.keys()
             if before.get(k, _MISSING) != after.get(k, _MISSING)}
    result = current.copy()
    for field in dirty:
        old, new = before.get(field, _MISSING), after.get(field, _MISSING)
        actual = current.get(field, _MISSING)
        if actual == new:
            continue
        if actual != old:
            if field in {"ask", "spoken"} and new is _MISSING:
                continue  # do not erase an intervening question
            return None
        if new is _MISSING:
            result.pop(field, None)
        else:
            result[field] = new
    return result


def merge_pending(runtime, owner_id, trip_id, before: dict, after: dict) -> bool:
    """Apply only this action's top-level changes. False means the same field changed."""
    key = _key(runtime, owner_id, trip_id)
    if redis_ready(runtime.redis):
        from redis.exceptions import WatchError
        for _ in range(5):
            try:
                with runtime.redis.pipeline() as pipe:
                    pipe.watch(key)
                    current = _decode(pipe.get(key))
                    next_state = _merge(before, after, current)
                    if next_state is None:
                        return False
                    if next_state == current:
                        return True
                    pipe.multi()
                    if next_state:
                        pipe.set(key, json.dumps(next_state, ensure_ascii=False), ex=TTL)
                    else:
                        pipe.delete(key)
                    pipe.execute()
                return True
            except WatchError:
                # Only retry the state merge, never the grant, decision or generation.
                continue
        return False
    with _LOCAL_GATE:
        if getattr(runtime, "pending_cards", None) is None:
            runtime.pending_cards = {}
        store = runtime.pending_cards
        result = _merge(before, after, _decode(store.get(key)))
        if result is None:
            return False
        if result:
            store[key] = json.dumps(result, ensure_ascii=False)
        else:
            store.pop(key, None)
        return True


def save_pending(runtime, owner_id, trip_id, payload: dict) -> dict:
    """作用：保存当前旅行未决定的卡片。
    输入：runtime、owner_id、trip_id、payload。
    输出：同一份 payload。
    """
    _write(runtime, owner_id, trip_id, payload)
    return payload


def read_pending(runtime, owner_id, trip_id) -> dict:
    """作用：读取当前旅行未决定的卡片。
    输入：runtime、owner_id、trip_id。
    输出：字典，没有则为空。
    """
    return _read(runtime, owner_id, trip_id) or {}


def drop_pending_proposal(runtime, owner_id, trip_id, proposal_id: str) -> None:
    """作用：行程卡被接受或拒绝后，从待决里拿掉这一张，另一张手账卡留下。
    输入：runtime、owner_id、trip_id、proposal_id。
    输出：无。
    """
    before = read_pending(runtime, owner_id, trip_id)
    pending = before.copy()
    proposal = pending.get("proposal") or {}
    if str(proposal.get("proposal_id") or "") != str(proposal_id):
        return
    pending.pop("proposal", None)
    pending.pop("ask", None)
    pending.pop("spoken", None)
    if not merge_pending(runtime, owner_id, trip_id, before, pending):
        from app.services.trips import TripError
        raise TripError(409, "PENDING_CHANGED")


def drop_pending_journal(runtime, owner_id, trip_id, journal_id: str) -> None:
    """作用：手账预览被采用后，从待决里拿掉这一张，行程卡留下。
    输入：runtime、owner_id、trip_id、journal_id。
    输出：无。
    """
    before = read_pending(runtime, owner_id, trip_id)
    pending = before.copy()
    journal = pending.get("journal") or {}
    if str(journal.get("journal_id") or "") != str(journal_id):
        return
    pending.pop("journal", None)
    pending.pop("ask", None)
    pending.pop("spoken", None)
    if not merge_pending(runtime, owner_id, trip_id, before, pending):
        from app.services.trips import TripError
        raise TripError(409, "PENDING_CHANGED")


def drop_pending_journal_preview(runtime, owner_id, trip_id) -> None:
    """作用：手账素材预览确认或放弃后移除待写预览，不影响其他待决卡。"""
    before = read_pending(runtime, owner_id, trip_id)
    pending = before.copy()
    if "journal_preview" not in pending:
        return
    pending.pop("journal_preview", None)
    pending.pop("ask", None)
    pending.pop("spoken", None)
    if not merge_pending(runtime, owner_id, trip_id, before, pending):
        from app.services.trips import TripError
        raise TripError(409, "PENDING_CHANGED")


def clear_pending(runtime, owner_id, trip_id) -> None:
    """作用：两张卡都决定后清掉。
    输入：runtime、owner_id、trip_id。
    输出：无。
    """
    key = _key(runtime, owner_id, trip_id)
    if redis_ready(runtime.redis):
        runtime.redis.delete(key)
    with _LOCAL_GATE:
        (getattr(runtime, "pending_cards", None) or {}).pop(key, None)


def _key(runtime, owner_id, trip_id) -> str:
    return f"pending-cards:{runtime.environment}:{owner_id}:{trip_id}"


def _write(runtime, owner_id, trip_id, payload: dict) -> None:
    raw = json.dumps(payload, ensure_ascii=False)
    key = _key(runtime, owner_id, trip_id)
    if redis_ready(runtime.redis):
        runtime.redis.set(key, raw, ex=TTL)
        return
    with _LOCAL_GATE:
        if getattr(runtime, "pending_cards", None) is None:
            runtime.pending_cards = {}
        runtime.pending_cards[key] = raw


def _read(runtime, owner_id, trip_id) -> dict | None:
    key = _key(runtime, owner_id, trip_id)
    if redis_ready(runtime.redis):
        return _decode(runtime.redis.get(key)) or None
    with _LOCAL_GATE:
        return _decode((getattr(runtime, "pending_cards", None) or {}).get(key)) or None
