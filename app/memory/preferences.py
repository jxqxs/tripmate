"""R9 旅行偏好：按账号、旅行和用途保存、更正、撤回与检索。

复用 app.memories 状态机与 M04 私人记忆索引。候选地点和路线只读业务服务输出，
偏好正文在复核当前版本和用途后才允许交给模型。
"""
from __future__ import annotations

import hashlib
import hmac
import re
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.retrieval.service import _knowledge_version, _lexical_rank, _visible_rows, load_rag
from app.services.cache import redis_ready
from app.services.trips import TripError, bind_user

ZONE = ZoneInfo("Asia/Shanghai")
PREF_KEYS = {"walk_max_min", "interest"}
PURPOSES = {"route_recommendation", "journal", "general"}
_CN = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _now(runtime) -> datetime:
    clock = getattr(runtime, "clock", None)
    moment = clock() if clock is not None else datetime.now(ZONE)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZONE)
    return moment


def _cn_number(token: str) -> int | None:
    token = (token or "").strip()
    if token.isdigit():
        return int(token)
    if not token:
        return None
    if token == "十":
        return 10
    if "十" in token:
        left, right = token.split("十", 1)
        tens = _CN.get(left, 1) if left else 1
        ones = _CN.get(right, 0) if right else 0
        return tens * 10 + ones
    if len(token) == 1 and token in _CN:
        return _CN[token]
    return None


def parse_minutes(value) -> int:
    """把显式分钟要求收成正整数，不猜测默认值。"""
    if isinstance(value, int) and not isinstance(value, bool):
        minutes = value
    else:
        raw = str(value or "").strip()
        match = re.search(r"(\d{1,4}|[零一二两三四五六七八九十]{1,3})", raw)
        minutes = _cn_number(match.group(1)) if match else None
    if minutes is None or minutes <= 0 or minutes > 720:
        raise TripError(422, "INVALID_INPUT")
    return int(minutes)


def normalize_value(key: str, value) -> str:
    if key == "walk_max_min":
        return str(parse_minutes(value))
    if key == "interest":
        text_value = str(value or "").strip()
        if not text_value or len(text_value) > 100:
            raise TripError(422, "INVALID_INPUT")
        return text_value
    raise TripError(422, "INVALID_INPUT")


def _scope_for(trip_id: uuid.UUID, scope: str) -> str:
    if scope == "trip":
        return f"trip:{trip_id}"
    if scope == "long_term":
        return "long_term"
    raise TripError(422, "INVALID_INPUT")


def _owner_hash(runtime, owner_id: uuid.UUID) -> str:
    return hmac.new(runtime.session_secret.encode(), str(owner_id).encode(), hashlib.sha256).hexdigest()


def _drop_cache(runtime, owner_id: uuid.UUID, key: str) -> None:
    """偏好写入、撤回后清热缓存与 M04 检索缓存。"""
    if not redis_ready(runtime.redis):
        return
    owner = _owner_hash(runtime, owner_id)
    for pattern in (
        f"tm:v5:{runtime.environment}:memory:{owner}:{key}",
        f"tm:v5:{runtime.environment}:rag:{owner}:*",
    ):
        try:
            keys = list(runtime.redis.scan_iter(match=pattern))
            if keys:
                runtime.redis.delete(*keys)
        except Exception:
            # Redis 不可用时数据库仍是唯一事实来源。
            return


def _item(row) -> dict:
    return {
        "id": str(row["id"]),
        "ref": str(row["id"]),
        "key": row["key"],
        "value": row["value"],
        "scope": row["scope"],
        "trip_id": None if row.get("trip_id") is None else str(row["trip_id"]),
        "purpose": row.get("purpose") or "route_recommendation",
        "allow_model": bool(row.get("allow_model")),
        "source_ref": row["source_ref"],
        "state": row["state"],
        "version": int(row["version"]),
    }


def save_preference(
    runtime,
    owner_id: uuid.UUID,
    trip_id: uuid.UUID | None,
    key: str,
    value,
    *,
    source_ref: str | None = None,
    purpose: str = "route_recommendation",
    allow_model: bool = True,
    scope: str = "trip",
    allow_long_term: bool = False,
) -> dict:
    """显式保存或更正一条偏好。scope=trip 只影响当前旅行。"""
    key = str(key or "").strip()
    if key not in PREF_KEYS:
        raise TripError(422, "INVALID_INPUT")
    if purpose not in PURPOSES:
        raise TripError(422, "INVALID_INPUT")
    if scope == "long_term" and not allow_long_term:
        raise TripError(403, "LONG_TERM_NOT_AUTHORIZED")
    if scope == "trip" and trip_id is None:
        raise TripError(422, "INVALID_INPUT")
    value = normalize_value(key, value)
    scope_value = _scope_for(trip_id, scope) if scope == "trip" else "long_term"
    source = str(source_ref or f"pref-{uuid.uuid4().hex}").strip()
    if not source:
        raise TripError(422, "INVALID_INPUT")
    memory_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    chunk_id = uuid.uuid4()
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        if trip_id is not None:
            trip = conn.execute(text("SELECT id FROM app.trips WHERE id = :id"), {"id": trip_id}).first()
            if trip is None:
                raise TripError(404, "NOT_FOUND")
        blocked = conn.execute(
            text("SELECT 1 FROM app.memory_revocations WHERE environment = :environment AND owner_id = :owner AND source_ref = :source"),
            {"environment": runtime.environment, "owner": owner_id, "source": source},
        ).first()
        if blocked:
            raise TripError(409, "SOURCE_REVOKED")
        old = conn.execute(
            text(
                """
                SELECT id, index_doc_id, source_ref FROM app.memories
                WHERE environment = :environment AND owner_id = :owner AND scope = :scope AND key = :key AND state = 'active'
                FOR UPDATE
                """
            ),
            {"environment": runtime.environment, "owner": owner_id, "scope": scope_value, "key": key},
        ).mappings().first()
        if old is not None:
            conn.execute(
                text("UPDATE app.memories SET state = 'superseded' WHERE environment = :environment AND id = :id"),
                {"environment": runtime.environment, "id": old["id"]},
            )
            if old["index_doc_id"] is not None:
                conn.execute(text("SELECT app.revoke_private_memory(:environment, :doc)"), {"environment": runtime.environment, "doc": old["index_doc_id"]})
        version = conn.execute(
            text(
                """
                SELECT COALESCE(MAX(version), 0) + 1 FROM app.memories
                WHERE environment = :environment AND owner_id = :owner AND key = :key
                """
            ),
            {"environment": runtime.environment, "owner": owner_id, "key": key},
        ).scalar_one()
        conn.execute(
            text(
                """
                INSERT INTO app.memories (
                  environment, id, owner_id, kind, key, value, scope, source_ref, confidence,
                  state, version, supersedes, index_doc_id, trip_id, purpose, allow_model
                ) VALUES (
                  :environment, :id, :owner, 'preference', :key, :value, :scope, :source, 1,
                  'active', :version, :supersedes, :doc, :trip_id, :purpose, :allow_model
                )
                """
            ),
            {
                "environment": runtime.environment,
                "id": memory_id,
                "owner": owner_id,
                "key": key,
                "value": value,
                "scope": scope_value,
                "source": source,
                "version": int(version),
                "supersedes": None if old is None else old["id"],
                "doc": doc_id,
                "trip_id": trip_id if scope == "trip" else None,
                "purpose": purpose,
                "allow_model": bool(allow_model),
            },
        )
        conn.execute(
            text("SELECT app.index_private_memory(:environment, :doc, :chunk, :owner, :source, :title, :body)"),
            {
                "environment": runtime.environment,
                "doc": doc_id,
                "chunk": chunk_id,
                "owner": owner_id,
                "source": source,
                "title": key,
                "body": value,
            },
        )
        row = conn.execute(
            text("SELECT * FROM app.memories WHERE environment = :environment AND id = :id"),
            {"environment": runtime.environment, "id": memory_id},
        ).mappings().first()
    _drop_cache(runtime, owner_id, key)
    return _item(row)


def revoke_preference(
    runtime,
    owner_id: uuid.UUID,
    trip_id: uuid.UUID,
    key: str,
    *,
    scope: str = "trip",
    preserve: set[str] | None = None,
) -> dict:
    """撤回当前旅行指定偏好。保留其他偏好；旧来源进入撤销清单。"""
    key = str(key or "").strip()
    if key not in PREF_KEYS:
        raise TripError(422, "INVALID_INPUT")
    if preserve and key in preserve:
        raise TripError(422, "INVALID_INPUT")
    scope_value = _scope_for(trip_id, scope)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                """
                SELECT * FROM app.memories
                WHERE environment = :environment AND owner_id = :owner AND scope = :scope AND key = :key
                  AND state IN ('candidate', 'active', 'superseded')
                FOR UPDATE
                """
            ),
            {"environment": runtime.environment, "owner": owner_id, "scope": scope_value, "key": key},
        ).mappings().all()
        if not rows:
            raise TripError(404, "NOT_FOUND")
        conn.execute(
            text(
                """
                UPDATE app.memories SET state = 'revoked', revoked_at = now()
                WHERE environment = :environment AND owner_id = :owner AND scope = :scope AND key = :key
                  AND state IN ('candidate', 'active', 'superseded')
                """
            ),
            {"environment": runtime.environment, "owner": owner_id, "scope": scope_value, "key": key},
        )
        for row in rows:
            if row["index_doc_id"] is not None:
                conn.execute(text("SELECT app.revoke_private_memory(:environment, :doc)"), {"environment": runtime.environment, "doc": row["index_doc_id"]})
            conn.execute(
                text(
                    """
                    INSERT INTO app.memory_revocations (environment, owner_id, source_ref, memory_key, value)
                    VALUES (:environment, :owner, :source, :key, :value)
                    ON CONFLICT (environment, owner_id, source_ref) DO NOTHING
                    """
                ),
                {"environment": runtime.environment, "owner": owner_id, "source": row["source_ref"], "key": row["key"], "value": row["value"]},
            )
    _drop_cache(runtime, owner_id, key)
    try:
        from app.services.context_manager import ContextManager

        ContextManager.invalidate_summary_values(runtime, owner_id, [row["value"] for row in rows])  # 撤回后同步失效摘要旧值
    except Exception:
        pass
    return {"status": "revoked", "key": key, "count": len(rows)}


def _active_rows(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, purpose: str) -> list[dict]:
    trip_scope = f"trip:{trip_id}"
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                """
                SELECT * FROM app.memories
                WHERE environment = :environment AND owner_id = :owner AND kind = 'preference'
                  AND key IN ('walk_max_min', 'interest') AND state = 'active'
                  AND (expires_at IS NULL OR expires_at > :now)
                  AND purpose = :purpose
                  AND ((scope = :trip_scope AND trip_id = :trip) OR (scope = 'long_term' AND trip_id IS NULL))
                ORDER BY version DESC
                """
            ),
            {
                "environment": runtime.environment,
                "owner": owner_id,
                "now": _now(runtime),
                "purpose": purpose,
                "trip_scope": trip_scope,
                "trip": trip_id,
            },
        ).mappings().all()
    chosen: dict[str, dict] = {}
    for row in rows:
        item = _item(row)
        current = chosen.get(item["key"])
        if current is None or (item["scope"] == trip_scope and current["scope"] != trip_scope):
            chosen[item["key"]] = item
    return list(chosen.values())


def list_preferences(
    runtime,
    owner_id: uuid.UUID,
    trip_id: uuid.UUID,
    *,
    purpose: str = "route_recommendation",
    include_disallowed_model: bool = True,
) -> dict:
    items = _active_rows(runtime, owner_id, trip_id, purpose)
    if not include_disallowed_model:
        items = [item for item in items if item["allow_model"]]
    return {"items": items, "current_versions": {item["ref"]: item["version"] for item in items}}


def retrieve_preferences(
    runtime,
    owner_id: uuid.UUID,
    trip_id: uuid.UUID,
    *,
    purpose: str = "route_recommendation",
) -> dict:
    """先结构化限定当前有效偏好，再复用 M04 词面召回并记录来源与版本。

    未获得向量外发授权时只走本地关键词通道；向量结果为空并明确标记原因。
    """
    active = _active_rows(runtime, owner_id, trip_id, purpose)
    active_by_source = {item["source_ref"]: item for item in active}
    interest = next((item["value"] for item in active if item["key"] == "interest"), "")
    query = interest or "route recommendation preference walk interest"
    settings = load_rag(runtime.config_path)
    visible = _visible_rows(runtime, owner_id, "", "")
    private_rows = [
        row
        for row in visible
        if row.get("scope") == "private_memory"
        and row.get("source_key") in active_by_source
    ]
    ranked = _lexical_rank(query, private_rows, settings.lexical_top_k, settings.min_trigram)
    lexical = [
        {
            "chunk_id": str(row["id"]),
            "doc_id": str(row["doc_id"]),
            "title": row["title"],
            "version": int(row["version"] or 1),
            "source_key": row["source_key"],
            "preference_ref": active_by_source[row["source_key"]]["ref"],
            "preference_version": active_by_source[row["source_key"]]["version"],
        }
        for row in ranked
    ]
    fused = list(lexical)
    retrieval = {
        "mode": "keyword_only",
        "query": query,
        "vector_results": [],
        "vector_status": "skipped_no_outbound_authorization",
        "lexical_results": lexical,
        "fused_order": [row["chunk_id"] for row in fused],
        "refs": [row["preference_ref"] for row in fused],
        "versions": {row["preference_ref"]: row["preference_version"] for row in fused},
        "knowledge_version": _knowledge_version(runtime),
        "source": "m04_lexical_private_memory",
    }
    return {
        "items": active,
        "current_versions": {item["ref"]: item["version"] for item in active},
        "retrieval": retrieval,
    }
