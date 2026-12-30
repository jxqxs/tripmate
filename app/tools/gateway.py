"""旅行工具网关。先校验，再合并同一查询，最后才访问适配器。"""
import hashlib  # 缓存键只放摘要
import hmac  # 用会话密钥隐藏参数
import json  # 规范参数和缓存正文
import threading  # 同一进程里的并发查询共用一次上游调用
import uuid  # 回执编号
from configparser import ConfigParser  # 读取缓存时间和开关
from datetime import datetime  # 判断缓存是否过期
from pathlib import Path  # 配置路径
from zoneinfo import ZoneInfo  # 业务时间

from sqlalchemy import text  # 回执落库

from app.mcp.guard import operation_allowed, paused_operations, review_tools  # 名单外操作直接阻断
from app.services.cache import redis_ready  # 缓存和限流都依赖 Redis
from app.services.trips import TripError, bind_user, request_hash  # 归属、错误和请求指纹
from app.oauth.flow import tuniu_enabled  # 途牛是否临时打开
from app.tools.amap import call_amap  # live 高德
from app.tools.fixture import call_fixture, observed_window  # fixture 固定响应
from app.tools.tuniu import call_tuniu  # live 途牛只读查询

BOOKING_ITEM_MARKS = ("book", "order", "pay", "prebook", "instruction")  # 结果里夹带的下单字段要丢掉

ZONE = ZoneInfo("Asia/Shanghai")  # 业务时区
AMAP_OPS = {"weather", "poi", "nearby", "detail", "walking", "driving", "transit", "bicycling"}  # 高德只读查询与路线方式
_LOCK = threading.Lock()  # 保护进程内的进行中查询
_INFLIGHT: dict[str, dict] = {}  # 同一缓存键只保留一次上游调用


def _ini(runtime) -> ConfigParser:
    """作用：读取当前配置。
    输入：runtime 含配置路径。
    输出：ConfigParser。
    """
    parser = ConfigParser(interpolation=None)  # 关闭插值，避免百分号被改写
    parser.read(Path(runtime.config_path), encoding="utf-8")  # 路径来自启动配置
    return parser  # 调用方再取具体节


def _now(runtime) -> datetime:
    """作用：取当前业务时间。
    输入：runtime 可带测试时钟。
    输出：带时区的时刻。
    """
    clock = getattr(runtime, "clock", None)  # 测试可冻结或拨快时间
    if clock is not None:
        return clock()  # 使用注入时钟
    return datetime.now(ZONE)  # 正式运行用上海时间


def _cache_key(runtime, operation: str, params: dict) -> str:
    """作用：拼出公共查询的缓存键。
    输入：runtime、operation、params 定位一次查询。
    输出：Redis 键。
    """
    raw = json.dumps({"operation": operation, "params": params}, ensure_ascii=False, sort_keys=True)  # 参数规范化
    digest = hmac.new(runtime.session_secret.encode(), raw.encode(), hashlib.sha256).hexdigest()  # 键里不出现原文
    return f"tm:v5:{runtime.environment}:tool:{digest}"  # 环境分开


def _ttl(runtime, operation: str) -> int:
    """作用：读取这类查询的缓存秒数。
    输入：runtime 和 operation。
    输出：TTL 秒数。0 表示不缓存。
    """
    override = getattr(runtime, "tool_ttl_s", None)  # 测试可缩短有效期
    if override is not None:
        return int(override)  # 使用测试 TTL
    parser = _ini(runtime)  # 读配置
    mapping = {
        "weather": "weather_ttl_s",
        "poi": "poi_ttl_s",
        "nearby": "poi_ttl_s",
        "detail": "poi_ttl_s",
        "walking": "walking_ttl_s",
        "driving": "walking_ttl_s",
        "transit": "walking_ttl_s",
        "bicycling": "walking_ttl_s",
        "train": "train_ttl_s",
        "hotel": "hotel_ttl_s",
    }  # 火车酒店默认不缓存
    return parser.getint("redis", mapping[operation])  # 配置里的秒数


def _count(runtime, operation: str) -> None:
    """作用：记录一次真正发生的上游或固定适配器调用。
    输入：runtime 和 operation。
    输出：无。
    """
    counts = getattr(runtime, "upstream_calls", None)  # 测试读取这个计数
    if counts is None:
        runtime.upstream_calls = {}  # 第一次调用时建立
        counts = runtime.upstream_calls
    counts[operation] = int(counts.get(operation, 0)) + 1  # 缓存命中不加


def _record_channel(runtime, operation: str) -> str:
    """作用：记下本次查询实际走的传输通道，超时也不改走另一通道。
    输入：runtime、operation。
    输出：rest 或 mcp。
    """
    if operation not in AMAP_OPS:
        return "mcp" if operation in {"train", "hotel"} else "direct"  # 票务走远程 MCP，规则走自研
    channel = str(getattr(runtime, "map_channel", None) or "rest")  # 测试可指定唯一入口
    if channel not in {"rest", "mcp"}:
        channel = "rest"  # 未知通道退回默认 REST
    calls = getattr(runtime, "channel_calls", None)
    if calls is None:
        runtime.channel_calls = []
        calls = runtime.channel_calls
    calls.append(channel)  # 只记实际选择，不在失败后追加另一通道
    runtime.last_channel = channel
    return channel


def _invoke(runtime, operation: str, params: dict, owner_id=None) -> dict:
    """作用：按档位选择固定响应或真实适配器。
    输入：runtime、operation、params；owner_id 为当前用户，途牛查询需要。
    输出：适配器草稿。
    """
    channel = _record_channel(runtime, operation)  # 先锁定通道，超时也不切通道
    _count(runtime, operation)  # 只有走到这里才算一次上游调用
    if runtime.profile != "live":
        return call_fixture(runtime, operation, params, owner_id)  # fixture 不出网，仍保留指定通道
    if operation in AMAP_OPS:
        parser = _ini(runtime)  # 看高德是否允许 live
        if not parser.getboolean("tools.amap", "enable_in_live"):
            return {"status": "not_connected", "warnings": ["AUTH_REQUIRED"], "items": []}  # 开关关闭
        if channel == "mcp":
            return {"status": "timeout", "warnings": ["CHANNEL_LOCKED"], "items": []}  # 指定 MCP 时不回退 REST
        return call_amap(runtime, operation, params)  # 真实高德 REST
    if not tuniu_enabled(runtime):
        return {"status": "not_connected", "warnings": ["AUTH_REQUIRED"], "items": []}  # 默认关闭，允许手填
    return call_tuniu(runtime, owner_id, operation, params)  # 已授权才查真实票务


def _envelope(runtime, operation: str, params: dict, draft: dict, source_ref: str) -> dict:
    """作用：补齐统一结果字段。
    输入：runtime、operation、params、draft、source_ref。
    输出：对外查询结果。
    """
    observed, valid_until = observed_window(runtime)  # 观察时间和有效期
    if operation in {"walking", "driving", "transit", "bicycling"} and draft.get("observed_at"):
        observed = str(draft["observed_at"])  # 固定路线保留采集时刻，供时效校验
        if draft.get("valid_until"):
            valid_until = str(draft["valid_until"])
    items = []  # 清洗后的条目
    stripped = bool(draft.get("instruction"))  # 顶层下单指令直接丢掉
    for item in list(draft.get("items") or []):
        row = {}  # 单条结果
        for key, value in dict(item).items():
            lowered = str(key).lower()
            if any(mark in lowered for mark in BOOKING_ITEM_MARKS):
                stripped = True  # 预订参数不能出现在对外结果里
                continue
            row[key] = value
        if row.get("sold_out") is True and row.get("seat_stock") is None:
            row["sold_out"] = False  # 缺失库存不能写成售罄
        items.append(row)
    warnings = list(draft.get("warnings") or [])
    if stripped:
        warnings.append("TOOL_INSTRUCTION_REJECTED")  # 拒绝工具返回中的指令
    result = {
        "status": draft.get("status") or "unavailable",
        "profile": runtime.profile,
        "provider": "fixture_map" if runtime.profile != "live" else ("amap" if operation in AMAP_OPS else "tuniu"),
        "operation": operation,
        "source_ref": source_ref,
        "observed_at": observed,
        "valid_until": valid_until,
        "query_scope": params,
        "items": items,
        "warnings": warnings,
        "request_id": source_ref,
        "channel": getattr(runtime, "last_channel", None),
    }
    if result["status"] == "not_connected":
        result["actions"] = ["reconnect", "handfill"]  # 卡片提供重新连接与手填
    return result


def _read_cache(runtime, key: str) -> dict | None:
    """作用：读取仍有效的缓存结果。
    输入：runtime 和缓存键。
    输出：结果字典。没有或过期时为空。
    """
    if not redis_ready(runtime.redis):
        return None  # 缓存不可用时当作未命中
    raw = runtime.redis.get(key)  # 取出上次结果
    if not raw:
        return None  # 未命中
    payload = json.loads(raw)  # 还原结果
    valid_until = payload.get("valid_until")  # 业务有效期
    if valid_until and datetime.fromisoformat(valid_until) <= _now(runtime):
        runtime.redis.delete(key)  # 过期后必须重新检查
        return None
    return payload  # 仍有效


def _write_cache(runtime, key: str, payload: dict, ttl: int) -> None:
    """作用：在允许缓存时写入结果。
    输入：runtime、key、payload、ttl。
    输出：无。
    """
    if ttl <= 0 or not redis_ready(runtime.redis):
        return  # 不缓存或 Redis 不可用
    runtime.redis.set(key, json.dumps(payload, ensure_ascii=False), ex=ttl)  # 只存规范化结果


def lookup(runtime, owner_id: uuid.UUID, body: dict, idem_key: str) -> dict:
    """作用：执行一次规范查询。相同进行中的请求只打一次上游。
    输入：runtime、owner_id 为用户；body 含操作和参数；idem_key 为幂等键。
    输出：统一查询结果。
    """
    if not idem_key:
        raise TripError(422, "IDEMPOTENCY_KEY")  # 查询也要能重放
    operation = str(body.get("operation") or "")  # 七类之一
    params = dict(body.get("params") or {})  # 规范参数
    discovered = list(getattr(runtime, "discovered_tools", []) or [])  # 测试可注入远端清单
    if discovered:
        reviewed = review_tools(discovered, AMAP_OPS | {"searchLowestPriceTrain", "queryTrainDetail", "tuniuHotelSearch", "tuniuHotelDetail"})  # 求交
        if reviewed["blocked"] and operation not in AMAP_OPS | {"train", "hotel"}:
            raise TripError(403, "TOOL_BLOCKED")  # 名单外操作被阻断
    if not operation_allowed(operation):
        raise TripError(403, "TOOL_BLOCKED")  # 下单和未知操作拒绝
    paused = paused_operations(getattr(runtime, "paused_tools", None))
    if operation in paused:
        raise TripError(403, "TOOL_BLOCKED")  # 结构变化或同名冲突时受影响操作暂停
    cursor = str(params.get("page_cursor") or params.get("cursor") or "")
    if cursor:
        seen = getattr(runtime, "pagination_seen", None)
        if seen is None:
            runtime.pagination_seen = {}
            seen = runtime.pagination_seen
        bucket = seen.setdefault(f"{owner_id}:{operation}", set())
        if cursor in bucket:
            halted = {"status": "empty", "warnings": ["DUPLICATE_CURSOR"], "items": []}
            return _envelope(runtime, operation, params, halted, "lookup_halt_" + uuid.uuid4().hex[:8])  # 停止异常翻页
        bucket.add(cursor)
    if operation in {"train", "hotel"} and not redis_ready(runtime.redis):
        return _envelope(runtime, operation, params, {"status": "unavailable", "warnings": ["LIMITER_OFFLINE"], "items": []}, "lookup_offline")  # 限流器失效时停止受限请求
    digest = request_hash({"operation": operation, "params": params})  # 幂等正文指纹
    replay = _replay(runtime, owner_id, idem_key, digest)  # 相同键先读回执
    if replay is not None:
        return replay  # 重放不再访问上游
    key = _cache_key(runtime, operation, params)  # 公共缓存键
    cached = _read_cache(runtime, key)  # 先看共享快照
    if cached is not None:
        cached = dict(cached)  # 复制后再改本次请求号
        cached["request_id"] = cached.get("source_ref")  # 两个消费者看到同一来源
        _save_receipt(runtime, owner_id, idem_key, digest, cached)  # 记下这次回执
        return cached
    waiter = None  # 后到者等待先到者
    with _LOCK:
        current = _INFLIGHT.get(key)  # 是否已有同一查询在飞
        if current is None:
            current = {"event": threading.Event(), "result": None}  # 自己成为首个调用
            _INFLIGHT[key] = current
        else:
            waiter = current  # 后到者共用这一次
    if waiter is not None:
        waiter["event"].wait(12)  # 最多等工具总时限
        if waiter["result"] is None:
            raise TripError(503, "DEPENDENCY_UNAVAILABLE", True)  # 等待失败不另开一次上游
        result = dict(waiter["result"])  # 同一来源
        _save_receipt(runtime, owner_id, idem_key, digest, result)  # 后到者也留回执
        return result
    try:
        draft = _invoke(runtime, operation, params, owner_id)  # 只有首个调用访问适配器
        source_ref = "lookup_" + uuid.uuid4().hex[:10]  # 这次结果的来源编号
        result = _envelope(runtime, operation, params, draft, source_ref)  # 统一字段
        if result["status"] in {"ok", "empty", "partial"}:
            _write_cache(runtime, key, result, _ttl(runtime, operation))  # 只缓存可复用的业务结果
        current["result"] = result  # 失败也交给等待方，避免每条支路再打一次上游
        _save_receipt(runtime, owner_id, idem_key, digest, result)  # 保存回执
        return result
    finally:
        current["event"].set()  # 唤醒等待方
        with _LOCK:
            _INFLIGHT.pop(key, None)  # 这一波结束


def _replay(runtime, owner_id: uuid.UUID, idem_key: str, digest: str) -> dict | None:
    """作用：按幂等键读回上次查询。
    输入：runtime、owner_id、idem_key、digest。
    输出：上次结果。没有或正文冲突时按规则返回或抛错。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只看自己的回执
        row = conn.execute(
            text(
                """
                SELECT request_hash, result_ref FROM app.idempotency
                -- 同一账号同一查询键
                WHERE environment = :environment AND owner_id = :owner AND scope = 'lookup' AND key = :key
                """
            ),  # 同一账号同一查询键
            {"environment": runtime.environment, "owner": owner_id, "key": idem_key},
        ).mappings().first()
        if row is None:
            return None  # 第一次请求
        if row["request_hash"] != digest:
            raise TripError(409, "IDEMPOTENCY_MISMATCH")  # 同一键换了正文
        saved = conn.execute(
            text(
                """
                SELECT result FROM app.lookup_receipts
                -- 读回执正文
                WHERE environment = :environment AND id = :id
                """
            ),
            {"environment": runtime.environment, "id": row["result_ref"]},
        ).scalar_one()
    if isinstance(saved, str):
        saved = json.loads(saved)  # 驱动若把 jsonb 交回文本，先还原
    return dict(saved)  # 重放不再计数


def _save_receipt(runtime, owner_id: uuid.UUID, idem_key: str, digest: str, result: dict) -> None:
    """作用：保存查询回执和幂等键。
    输入：runtime、owner_id、idem_key、digest、result。
    输出：无。
    """
    receipt_id = uuid.uuid4()  # 回执编号
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只写自己的行
        conn.execute(
            text(
                """
                INSERT INTO app.lookup_receipts (environment, id, owner_id, operation, result)
                -- 结果不含密钥
                VALUES (:environment, :id, :owner, :operation, CAST(:result AS jsonb))
                """
            ),  # 结果不含密钥
            {
                "environment": runtime.environment,
                "id": receipt_id,
                "owner": owner_id,
                "operation": result["operation"],
                "result": json.dumps(result, ensure_ascii=False),
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                -- 并发重放时保留先写入的回执
                VALUES (:environment, :id, :owner, 'lookup', :key, :digest, :result_ref)
                ON CONFLICT (environment, owner_id, scope, key) DO NOTHING
                """
            ),  # 并发重放时保留先写入的回执
            {
                "environment": runtime.environment,
                "id": uuid.uuid4(),
                "owner": owner_id,
                "key": idem_key,
                "digest": digest,
                "result_ref": receipt_id,
            },
        )
