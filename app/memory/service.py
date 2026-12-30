"""记忆候选、确认、更正和删除。

模型或调用方只能提出候选。用户确认后才进入 active。
同一偏好键同时只有一个有效版本。删除后，旧来源不能再被读回。
"""
import hashlib  # 缓存键只放摘要
import hmac  # 用会话密钥隐藏用户编号
import uuid  # 记忆、来源和索引文档都由服务端生成
from datetime import date, datetime, timedelta  # 当天覆盖和短期失效
from zoneinfo import ZoneInfo  # 日期按上海时区

from sqlalchemy import text  # 记忆读写全部参数化

from app.services.cache import redis_ready  # 缓存不可用时直接读数据库
from app.services.trips import TripError, bind_user  # 统一错误和行级安全

ZONE = ZoneInfo("Asia/Shanghai")  # 业务日期
KINDS = {"short_term", "preference", "travel_fact", "relation"}  # 允许的四类记忆
TOP_K = 4  # 一次最多召回 4 条长期记忆


def _cache_key(runtime, owner_id: uuid.UUID, key: str) -> str:
    """作用：拼出一条偏好的热缓存键。
    输入：runtime 提供环境和密钥；owner_id 为用户；key 为偏好键。
    输出：Redis 键。
    """
    owner = hmac.new(runtime.session_secret.encode(), str(owner_id).encode(), hashlib.sha256).hexdigest()  # 键里不出现用户原文
    return f"tm:v5:{runtime.environment}:memory:{owner}:{key}"  # 环境分开，fixture 读不到 live


def _drop_cache(runtime, owner_id: uuid.UUID, key: str) -> None:
    """作用：删掉一条偏好的热缓存以及该账号的 M04 检索缓存。
    输入：runtime、owner_id、key 定位缓存。
    输出：无。
    """
    if redis_ready(runtime.redis):
        runtime.redis.delete(_cache_key(runtime, owner_id, key))  # 更正或删除后不能再命中旧值
        owner = hmac.new(runtime.session_secret.encode(), str(owner_id).encode(), hashlib.sha256).hexdigest()
        try:
            keys = list(runtime.redis.scan_iter(match=f"tm:v5:{runtime.environment}:rag:{owner}:*"))
            if keys:
                runtime.redis.delete(*keys)  # 私人记忆版本变了，旧检索命中作废
        except Exception:
            pass


def _row(row) -> dict:
    """作用：把记忆行收成接口字典。
    输入：row 为查询行。
    输出：记忆字典。
    """
    extra = dict(row)
    return {
        "id": str(row["id"]),  # 这一版编号
        "kind": row["kind"],  # 记忆类别
        "key": row["key"],  # 偏好键
        "value": row["value"],  # 内容
        "scope": row["scope"],  # 长期或当天
        "source_ref": row["source_ref"],  # 来源
        "state": row["state"],  # 候选、有效、已替换或已删除
        "version": row["version"],  # 版本号
        "expires_at": None if row["expires_at"] is None else row["expires_at"].isoformat(),  # 失效时间
        "trip_id": None if extra.get("trip_id") is None else str(extra.get("trip_id")),
        "purpose": extra.get("purpose") or "route_recommendation",
        "allow_model": bool(extra.get("allow_model")) if "allow_model" in extra else False,
    }


def propose(runtime, owner_id: uuid.UUID, body: dict) -> dict:
    """作用：写入一条待确认候选。未确认前不参与推荐。
    输入：runtime、owner_id 为用户；body 含类别、键、值和可选来源。
    输出：候选记忆。
    """
    kind = str(body.get("kind") or "")  # 必须是四类之一
    key = str(body.get("key") or "").strip()  # 偏好键
    value = str(body.get("value") or "").strip()  # 内容
    if kind not in KINDS or not key or not value:
        raise TripError(422, "INVALID_INPUT")  # 缺字段就拒绝
    memory_id = uuid.uuid4()  # 新候选编号
    source = str(body.get("source_ref") or f"user-{uuid.uuid4().hex}")  # 没给来源时新建一个
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 行级安全只写自己的行
        blocked = conn.execute(
            text(
                """
                SELECT 1 FROM app.memory_revocations
                WHERE environment = :environment AND owner_id = :owner AND source_ref = :source
                """
            ),  # 已撤销的来源不能再次入库
            {"environment": runtime.environment, "owner": owner_id, "source": source},
        ).first()
        if blocked:
            raise TripError(409, "SOURCE_REVOKED")  # 用户要重新提交时必须换新来源
        version = conn.execute(
            text(
                """
                SELECT COALESCE(MAX(version), 0) + 1 FROM app.memories
                WHERE environment = :environment AND owner_id = :owner AND key = :key
                """
            ),  # 版本按这个偏好键递增
            {"environment": runtime.environment, "owner": owner_id, "key": key},
        ).scalar_one()
        conn.execute(
            text(
                """
                INSERT INTO app.memories (
                  environment, id, owner_id, kind, key, value, scope, source_ref, confidence, state, expires_at, version
                ) VALUES (
                  :environment, :id, :owner, :kind, :key, :value, :scope, :source, 1, 'candidate', :expires_at, :version
                )
                """
            ),  # 先停在 candidate，确认前推荐接口读不到
            {
                "environment": runtime.environment, "id": memory_id, "owner": owner_id, "kind": kind, "key": key,
                "value": value, "scope": str(body.get("scope") or "long_term"), "source": source,
                "expires_at": body.get("expires_at"), "version": version,
            },
        )
    return {"id": str(memory_id), "state": "candidate", "key": key, "value": value, "version": int(version), "source_ref": source}  # 返回候选


def confirm(runtime, owner_id: uuid.UUID, memory_id: uuid.UUID) -> dict:
    """作用：确认候选，并让同一偏好键的旧有效版本退出。
    输入：runtime、owner_id 为用户；memory_id 为候选编号。
    输出：生效后的记忆。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只能确认自己的候选
        row = conn.execute(
            text("SELECT * FROM app.memories WHERE environment = :environment AND id = :id FOR UPDATE"),  # 锁住这一行
            {"environment": runtime.environment, "id": memory_id},
        ).mappings().first()
        if row is None:
            raise TripError(404, "NOT_FOUND")  # 别人的编号也表现为不存在
        if row["state"] != "candidate":
            raise TripError(409, "NOT_CANDIDATE")  # 只有候选可以确认
        old = conn.execute(
            text(
                """
                SELECT id, index_doc_id, source_ref, value FROM app.memories
                WHERE environment = :environment AND owner_id = :owner AND scope = :scope AND key = :key AND state = 'active'
                FOR UPDATE
                """
            ),  # 锁住当前有效版本，避免两条同时生效
            {"environment": runtime.environment, "owner": owner_id, "scope": row["scope"], "key": row["key"]},
        ).mappings().first()
        if old is not None:
            conn.execute(
                text("UPDATE app.memories SET state = 'superseded' WHERE environment = :environment AND id = :id"),  # 旧版退出推荐
                {"environment": runtime.environment, "id": old["id"]},
            )
            if old["index_doc_id"] is not None:
                conn.execute(text("SELECT app.revoke_private_memory(:environment, :doc)"), {"environment": runtime.environment, "doc": old["index_doc_id"]})  # 旧向量立即不可读
        doc_id = uuid.uuid4()  # 新版检索文档
        chunk_id = uuid.uuid4()  # 新版切片
        conn.execute(
            text("SELECT app.index_private_memory(:environment, :doc, :chunk, :owner, :source, :title, :body)"),  # SQL 新值立即生效
            {
                "environment": runtime.environment, "doc": doc_id, "chunk": chunk_id, "owner": owner_id,
                "source": row["source_ref"], "title": row["key"], "body": row["value"],
            },
        )
        conn.execute(
            text(
                """
                UPDATE app.memories
                SET state = 'active', supersedes = :supersedes, index_doc_id = :doc
                WHERE environment = :environment AND id = :id
                """
            ),  # 候选变成有效版本
            {"environment": runtime.environment, "id": memory_id, "supersedes": None if old is None else old["id"], "doc": doc_id},
        )
        conn.execute(
            text(
                """
                INSERT INTO app.outbox (environment, id, owner_id, topic, payload)
                VALUES (:environment, :id, :owner, 'memory.confirmed', CAST(:payload AS jsonb))
                """
            ),  # 确认事件留给后续索引任务，当前值已经可从 SQL 读到
            {
                "environment": runtime.environment, "id": uuid.uuid4(), "owner": owner_id,
                "payload": '{"memory_id":"%s","key":"%s","version":%s}' % (memory_id, row["key"], row["version"]),
            },
        )
        key = row["key"]  # 提交后清缓存
        result = _row({**dict(row), "state": "active"})  # 返回生效结果
    _drop_cache(runtime, owner_id, key)  # 旧热缓存作废
    return result  # 新值已经生效


def revise(runtime, owner_id: uuid.UUID, memory_id: uuid.UUID, value: str) -> dict:
    """作用：按已有记忆提出更正候选。确认前旧值继续有效。
    输入：runtime、owner_id 为用户；memory_id 为当前记忆；value 为新内容。
    输出：新的候选。
    """
    value = (value or "").strip()  # 去掉空白
    if not value:
        raise TripError(422, "INVALID_INPUT")  # 空更正没有意义
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只能改自己的记忆
        row = conn.execute(
            text("SELECT * FROM app.memories WHERE environment = :environment AND id = :id"),  # 读出被更正的那一版
            {"environment": runtime.environment, "id": memory_id},
        ).mappings().first()
    if row is None or row["state"] not in {"active", "candidate"}:
        raise TripError(404, "NOT_FOUND")  # 已删除或已替换的版本不能直接改
    return propose(runtime, owner_id, {"kind": row["kind"], "key": row["key"], "value": value, "scope": row["scope"]})  # 更正也先成为候选


def delete(runtime, owner_id: uuid.UUID, memory_id: uuid.UUID) -> dict:
    """作用：删除记忆，并记下撤销来源，阻止旧值回流。
    输入：runtime、owner_id 为用户；memory_id 为要删除的记忆。
    输出：删除结果。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只能删自己的记忆
        row = conn.execute(
            text("SELECT * FROM app.memories WHERE environment = :environment AND id = :id FOR UPDATE"),  # 锁住这一版
            {"environment": runtime.environment, "id": memory_id},
        ).mappings().first()
        if row is None:
            raise TripError(404, "NOT_FOUND")  # 看不见就当不存在
        conn.execute(
            text(
                """
                UPDATE app.memories SET state = 'revoked', revoked_at = now()
                WHERE environment = :environment AND owner_id = :owner AND key = :key AND state IN ('candidate', 'active', 'superseded')
                """
            ),  # 同一偏好键的各版本一起退出
            {"environment": runtime.environment, "owner": owner_id, "key": row["key"]},
        )
        docs = conn.execute(
            text(
                """
                SELECT index_doc_id FROM app.memories
                WHERE environment = :environment AND owner_id = :owner AND key = :key AND index_doc_id IS NOT NULL
                """
            ),  # 找出需要撤销的检索文档
            {"environment": runtime.environment, "owner": owner_id, "key": row["key"]},
        ).scalars().all()
        for doc_id in docs:
            conn.execute(text("SELECT app.revoke_private_memory(:environment, :doc)"), {"environment": runtime.environment, "doc": doc_id})  # 旧向量不可再读
        conn.execute(
            text(
                """
                INSERT INTO app.memory_revocations (environment, owner_id, source_ref, memory_key, value)
                VALUES (:environment, :owner, :source, :key, :value)
                ON CONFLICT (environment, owner_id, source_ref) DO NOTHING
                """
            ),  # 来源进入撤销清单
            {"environment": runtime.environment, "owner": owner_id, "source": row["source_ref"], "key": row["key"], "value": row["value"]},
        )
        key = row["key"]  # 提交后清缓存
    _drop_cache(runtime, owner_id, key)  # 热缓存不能再返回旧值
    try:
        from app.services.context_manager import ContextManager

        ContextManager.invalidate_summary_values(runtime, owner_id, [row["value"]])  # 删除后同步失效摘要里的旧值引用
    except Exception:
        pass
    return {"id": str(memory_id), "state": "revoked", "key": key}  # 删除完成


def list_memories(runtime, owner_id: uuid.UUID) -> dict:
    """作用：列出当前用户的候选和有效记忆。
    输入：runtime、owner_id 为用户。
    输出：记忆列表。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只看见自己的行
        rows = conn.execute(
            text(
                """
                SELECT * FROM app.memories
                WHERE environment = :environment AND state IN ('candidate', 'active')
                ORDER BY key, version
                """
            ),  # 已替换和已删除不出现在当前列表
            {"environment": runtime.environment},
        ).mappings().all()
    return {"items": [_row(row) for row in rows]}  # 候选也会列出，但标明 state


def history(runtime, owner_id: uuid.UUID, memory_id: uuid.UUID) -> dict:
    """作用：回查同一偏好键的修订历史。
    输入：runtime、owner_id 为用户；memory_id 为其中一版的编号。
    输出：按版本排列的历史。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只能看自己的历史
        row = conn.execute(
            text("SELECT key FROM app.memories WHERE environment = :environment AND id = :id"),  # 先找到偏好键
            {"environment": runtime.environment, "id": memory_id},
        ).mappings().first()
        if row is None:
            raise TripError(404, "NOT_FOUND")  # 看不见就当不存在
        rows = conn.execute(
            text(
                """
                SELECT * FROM app.memories
                WHERE environment = :environment AND key = :key
                ORDER BY version
                """
            ),  # 含已替换和已删除，便于回查
            {"environment": runtime.environment, "key": row["key"]},
        ).mappings().all()
    return {"key": row["key"], "items": [_row(item) for item in rows]}  # 修订历史


def active_value(runtime, owner_id: uuid.UUID, key: str) -> dict | None:
    """作用：读取一条偏好的当前有效值，优先使用热缓存。
    输入：runtime、owner_id 为用户；key 为偏好键。
    输出：有效记忆。没有时为空。
    """
    cache_key = _cache_key(runtime, owner_id, key)  # 热缓存键
    if redis_ready(runtime.redis):
        cached = runtime.redis.get(cache_key)  # 先看缓存
        if cached:
            current = _load_active(runtime, owner_id, key)  # 命中后仍回数据库核对
            if current is None or current["value"] != cached:
                _drop_cache(runtime, owner_id, key)  # 缓存和数据库不一致就丢掉缓存
                return current  # 以数据库为准
            return current  # 核对通过
    current = _load_active(runtime, owner_id, key)  # 缓存未命中，直接读库
    if current is not None and redis_ready(runtime.redis):
        runtime.redis.set(cache_key, current["value"], ex=300)  # 只缓存当前有效值
    return current  # 可能为空


def _load_active(runtime, owner_id: uuid.UUID, key: str) -> dict | None:
    """作用：从数据库读取当前有效记忆。
    输入：runtime、owner_id 为用户；key 为偏好键。
    输出：有效记忆。没有时为空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 行级安全
        row = conn.execute(
            text(
                """
                SELECT * FROM app.memories
                WHERE environment = :environment AND key = :key AND state = 'active' AND scope = 'long_term'
                  AND (expires_at IS NULL OR expires_at > now())
                """
            ),  # 候选和已删除都读不到
            {"environment": runtime.environment, "key": key},
        ).mappings().first()
    return None if row is None else _row(row)  # 没有有效版本时为空


def set_day_override(runtime, owner_id: uuid.UUID, key: str, value: str, on_date: date, source_ref: str) -> dict:
    """作用：用当天指令覆盖一次安排，不改长期偏好。
    输入：runtime、owner_id 为用户；key、value 为覆盖内容；on_date 为日期；source_ref 为来源。
    输出：覆盖结果。
    """
    key = key.strip()  # 偏好键
    value = value.strip()  # 当天值
    if not key or not value:
        raise TripError(422, "INVALID_INPUT")  # 空覆盖拒绝
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只写自己的覆盖
        conn.execute(
            text(
                """
                INSERT INTO app.memory_overrides (environment, owner_id, key, value, on_date, source_ref)
                VALUES (:environment, :owner, :key, :value, :on_date, :source)
                ON CONFLICT (environment, owner_id, key, on_date)
                DO UPDATE SET value = EXCLUDED.value, source_ref = EXCLUDED.source_ref
                """
            ),  # 同一天只保留最新指令
            {"environment": runtime.environment, "owner": owner_id, "key": key, "value": value, "on_date": on_date, "source": source_ref},
        )
    long_term = active_value(runtime, owner_id, key)  # 长期偏好保持原值
    return {"key": key, "value": value, "on_date": on_date.isoformat(), "long_term": None if long_term is None else long_term["value"]}  # 同时返回长期值，便于核对没被改写


def effective(runtime, owner_id: uuid.UUID, key: str, on_date: date) -> dict:
    """作用：计算某一天实际采用的值。当天指令优先，但不改长期偏好。
    输入：runtime、owner_id 为用户；key 为偏好键；on_date 为日期。
    输出：有效值和来源层级。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只读自己的覆盖
        override = conn.execute(
            text(
                """
                SELECT value, source_ref FROM app.memory_overrides
                WHERE environment = :environment AND key = :key AND on_date = :on_date
                """
            ),  # 只取这一天的指令
            {"environment": runtime.environment, "key": key, "on_date": on_date},
        ).mappings().first()
    long_term = active_value(runtime, owner_id, key)  # 长期有效值
    if override is not None:
        return {"key": key, "value": override["value"], "layer": "day", "long_term": None if long_term is None else long_term["value"], "version": None if long_term is None else long_term["version"]}  # 当天覆盖
    if long_term is None:
        return {"key": key, "value": None, "layer": "none", "long_term": None, "version": None}  # 没有可用记忆
    return {"key": key, "value": long_term["value"], "layer": "long_term", "long_term": long_term["value"], "version": long_term["version"], "id": long_term["id"], "source_ref": long_term["source_ref"]}  # 使用长期偏好


def recall(runtime, owner_id: uuid.UUID, query: str) -> list[dict]:
    """作用：按问题召回最多 4 条已确认记忆。
    输入：runtime、owner_id 为用户；query 为问题。
    输出：有效记忆列表。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 先按账号过滤
        rows = conn.execute(
            text(
                """
                SELECT * FROM app.memories
                WHERE environment = :environment AND state = 'active'
                  AND (expires_at IS NULL OR expires_at > now())
                ORDER BY version DESC
                """
            ),  # 未确认候选不会出现
            {"environment": runtime.environment},
        ).mappings().all()
    picked = []  # 相关记忆
    for row in rows:
        if row["key"] in query or row["value"] in query or any(token in query for token in ("出发", "到站", "偏好") if token in row["value"] or token in row["key"] or token in query):
            picked.append(_row(row))  # 问题和这条记忆有关
        if len(picked) >= TOP_K:
            break  # 最多 4 条
    if not picked and rows and any(word in query for word in ("通常", "记得", "偏好", "到站", "出发")):
        picked = [_row(row) for row in rows[:TOP_K]]  # 明确在问已记住的安排时，返回当前有效记忆
    return picked  # 可能为空


def ask(runtime, owner_id: uuid.UUID, query: str, on_date: date | None = None) -> dict:
    """作用：用当前有效记忆回答问题。已删除的旧值不会出现。
    输入：runtime、owner_id 为用户；query 为问题；on_date 可指定日期。
    输出：回答和引用的记忆版本。
    """
    day = on_date or datetime.now(ZONE).date()  # 没给日期时用今天
    found = recall(runtime, owner_id, query)  # 只召回有效记忆
    if "出发" in query:
        current = effective(runtime, owner_id, "depart_after", day)  # 出发偏好要算上当天覆盖
        if current["value"]:
            return {"status": "ok", "answer": current["value"], "version": current["version"], "layer": current["layer"], "items": found}  # 返回当前有效出发安排
    if "到站" in query:
        current = effective(runtime, owner_id, "arrive_by", day)  # 到站时间
        if current["value"]:
            return {"status": "ok", "answer": current["value"], "version": current["version"], "layer": current["layer"], "items": found}  # 返回当前有效到站时间
    if any(token in query for token in ("放松", "听雨", "手账")):
        try:
            from app.privacy.service import journal_notes  # 跨会话引用手账原句，不把疲惫写成偏好

            notes = journal_notes(runtime, owner_id)
        except Exception:
            notes = []
        if notes:
            top = notes[0]
            return {
                "status": "ok",
                "answer": top["text"],
                "version": None,
                "layer": "journal",
                "source_id": top["journal_id"],
                "items": notes,
            }
    if not found:
        return {"status": "missing", "answer": "没有已确认的相关记忆。", "version": None, "layer": "none", "items": []}  # 删除后或从未确认时明确缺失
    top = found[0]  # 最相关的一条
    return {"status": "ok", "answer": top["value"], "version": top["version"], "layer": "long_term", "items": found}  # 只使用有效版本


def revoked_values(runtime, owner_id: uuid.UUID) -> list[str]:
    """作用：取出已撤销的旧值，供回读时屏蔽。
    输入：runtime、owner_id 为用户。
    输出：旧值列表。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只读自己的撤销清单
        rows = conn.execute(
            text("SELECT value FROM app.memory_revocations WHERE environment = :environment"),  # 旧值
            {"environment": runtime.environment},
        ).scalars().all()
        gone = conn.execute(
            text("SELECT value FROM app.memories WHERE environment = :environment AND state IN ('superseded', 'revoked')"),  # 已替换的旧值也不能再展示
            {"environment": runtime.environment},
        ).scalars().all()
    return list(dict.fromkeys([*rows, *gone]))  # 去重后返回


def mask_text(text_value: str, banned: list[str]) -> str:
    """作用：把已撤销或已替换的旧值从回读文本里屏蔽。
    输入：text_value 为原文；banned 为不能再出现的旧值。
    输出：屏蔽后的文本。
    """
    masked = text_value  # 从原文开始替换
    for value in banned:
        if value and value in masked:
            masked = masked.replace(value, "（已删除的内容）")  # 旧值不再原样返回
    return masked  # 没有旧值时原文不变


def rebuild_summary(runtime, owner_id: uuid.UUID) -> dict:
    """作用：只用仍有效的记忆重建摘要，不把旧值写回去。
    输入：runtime、owner_id 为用户。
    输出：当前有效记忆组成的摘要。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只读自己的有效记忆
        rows = conn.execute(
            text(
                """
                SELECT key, value, version, source_ref FROM app.memories
                WHERE environment = :environment AND state = 'active'
                ORDER BY key
                """
            ),  # 摘要只从仍有效的来源重建
            {"environment": runtime.environment},
        ).mappings().all()
    items = [{"key": row["key"], "value": row["value"], "version": row["version"], "source_ref": row["source_ref"]} for row in rows]  # 结构化摘要
    return {"items": items, "text": "；".join(f"{item['key']}={item['value']}" for item in items)}  # 没有有效记忆时文本为空串
