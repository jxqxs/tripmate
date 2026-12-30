"""途牛火车和酒店只读查询。只调用白名单工具，不开放下单。"""
import json  # 解析 MCP JSON 或 SSE 数据
import logging  # 不写令牌和原始报文

from app.mcp.guard import HOTEL_TOOLS, TRAIN_TOOLS, review_tools  # 只读白名单
from app.oauth.discover import resource_url  # 锁定 MCP 地址
from app.oauth.flow import access_token, refresh_tokens  # 取用户令牌
from app.oauth.http import request  # 受控出站
from app.services.trips import TripError  # 未连接和上游失败

log = logging.getLogger("tripmate.oauth")  # 查询日志
PROTOCOL = "2025-11-25"  # 与配置锁定的协议版本一致
READ_TOOLS = TRAIN_TOOLS | HOTEL_TOOLS  # 搜索和详情


def _yuan_to_fen(value) -> int | None:
    """作用：把元金额转成整数分。无效时为空，不写成 0。
    输入：value 为上游金额。
    输出：分数。无法确认时为空。
    """
    if value in {None, ""}:
        return None  # 缺价保持未知
    try:
        text = str(value).strip()  # 去掉空白
        if not text:
            return None  # 空串不是 0 元
        yuan = float(text)  # 途牛文档里的价格是元
    except (TypeError, ValueError):
        return None  # 非数字
    if yuan < 0:
        return None  # 负值无效
    return int(round(yuan * 100))  # 转成分


def _parse_mcp(response) -> dict:
    """作用：从 JSON 或 SSE 响应里取出 JSON-RPC 结果。
    输入：response 为 HTTP 响应。
    输出：结果字典。失败时抛出 BAD_RESPONSE。
    """
    text = response.text or ""  # 原始正文只在进程内解析
    payload = None  # 待解析对象
    if "data:" in text:
        for line in text.splitlines():
            if line.startswith("data:"):
                payload = json.loads(line[5:].strip())  # SSE 数据行
                break
    else:
        payload = response.json()  # 普通 JSON
    if not isinstance(payload, dict):
        raise TripError(503, "BAD_RESPONSE")  # 结构不对
    if payload.get("error") or (payload.get("result") or {}).get("isError"):
        raise TripError(503, "TOOL_ERROR")  # 工具执行错误不进入事实卡
    return payload.get("result") or payload  # 有的实现直接返回结果


def _mcp(runtime, url: str, token: str, method: str, params: dict | None, rpc_id: int, session_id: str | None) -> tuple[dict, str | None]:
    """作用：发送一次 MCP JSON-RPC 请求。
    输入：runtime、url、token、method、params、rpc_id、session_id。
    输出：结果和可能更新的会话号。
    """
    headers = {
        "Authorization": f"Bearer {token}",  # 用户访问令牌
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL,
    }  # 途牛要求的头
    if session_id:
        headers["Mcp-Session-Id"] = session_id  # 若上游给了会话号就带回
    body = {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params or {}}  # JSON-RPC
    if method.startswith("notifications/"):
        body = {"jsonrpc": "2.0", "method": method, "params": params or {}}  # 通知不带 id
    response = request(runtime, "POST", url, headers=headers, json=body)  # 受控出站
    if response.status_code == 401:
        raise TripError(401, "AUTH_REQUIRED")  # 令牌被拒绝
    if response.status_code == 429:
        raise TripError(429, "QUOTA", True)  # 限流
    new_session = response.headers.get("Mcp-Session-Id") or session_id  # 更新会话号
    if method.startswith("notifications/"):
        if response.status_code not in {200, 202, 204}:
            raise TripError(503, "BAD_RESPONSE")  # 通知失败
        return {}, new_session  # 通知没有结果体
    if response.status_code != 200:
        raise TripError(503, "BAD_RESPONSE")  # 其他 HTTP 失败
    return _parse_mcp(response), new_session  # 解析业务结果


def _session(runtime, url: str, token: str) -> str | None:
    """作用：完成 MCP 初始化并确认工具清单。
    输入：runtime、url、token。
    输出：会话号，可空。
    """
    result, session_id = _mcp(
        runtime,
        url,
        token,
        "initialize",
        {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "TripMate", "version": "5.0"}},
        1,
        None,
    )  # 握手
    _mcp(runtime, url, token, "notifications/initialized", {}, 2, session_id)  # 确认初始化
    listed, session_id = _mcp(runtime, url, token, "tools/list", {}, 3, session_id)  # 实时清单
    names = [str(item.get("name") or "") for item in (listed.get("tools") or [])]  # 远端工具名
    reviewed = review_tools(names, READ_TOOLS)  # 下单工具进入阻断名单
    runtime.discovered_tools = names  # 供审查接口查看
    runtime.blocked_tools = reviewed["blocked"]  # 记录被阻断项
    return session_id  # 后续调用带回


def _call_tool(runtime, owner_id, resource_name: str, tool: str, arguments: dict) -> dict:
    """作用：在白名单内调用一个只读工具。
    输入：runtime、owner_id、resource_name、tool、arguments。
    输出：工具结果。
    """
    if tool not in READ_TOOLS:
        raise TripError(403, "TOOL_BLOCKED")  # 下单和未知工具直接拒绝
    url = resource_url(resource_name)  # 锁定 MCP 地址
    token = access_token(runtime, owner_id, resource_name)  # 当前用户该资源的令牌
    try:
        session_id = _session(runtime, url, token)  # 初始化并核对清单
        result, _session_id = _mcp(runtime, url, token, "tools/call", {"name": tool, "arguments": arguments}, 4, session_id)  # 只调用白名单工具
    except TripError as exc:
        if exc.code != "AUTH_REQUIRED":
            raise  # 其他错误原样返回
        refresh_tokens(runtime, owner_id, resource_name)  # 令牌被拒绝时刷新一次
        token = access_token(runtime, owner_id, resource_name)  # 再取新令牌
        session_id = _session(runtime, url, token)  # 重新握手
        result, _session_id = _mcp(runtime, url, token, "tools/call", {"name": tool, "arguments": arguments}, 4, session_id)  # 重试这一次只读调用
    content = result.get("structuredContent") or result.get("content") or result  # 优先结构化结果
    if isinstance(content, list) and content and isinstance(content[0], dict) and content[0].get("text"):
        try:
            content = json.loads(content[0]["text"])  # 有限文本按 JSON 解析
        except ValueError as exc:
            raise TripError(503, "BAD_RESPONSE") from exc
    if not isinstance(content, dict):
        raise TripError(503, "BAD_RESPONSE")  # 无法规范化
    nested = content.get("result")  # 途牛有时再包一层 result
    if isinstance(nested, str) and nested[:1] in "{[":
        try:
            nested = json.loads(nested)  # 业务结果以 JSON 文本返回
        except ValueError as exc:
            raise TripError(503, "BAD_RESPONSE") from exc
    if isinstance(nested, dict) and "data" not in content and "hotels" not in content and "roomTypes" not in content:
        content = nested  # 展开业务结果
    return content  # 交给规范化函数


def _train_search_args(params: dict) -> dict:
    """作用：校验火车搜索参数。
    输入：params 为查询参数。
    输出：上游参数。缺项时抛出 422。
    """
    needed = ("departureCityName", "arrivalCityName", "departureDate")  # 首次搜索必填
    if any(not str(params.get(key) or "").strip() for key in needed):
        raise TripError(422, "INVALID_INPUT")  # 不沿用虚构城市
    args = {key: params[key] for key in needed}  # 只传白名单字段
    for key in ("searchType", "departureTime", "arrivalTime", "pageNum", "queryId"):
        if params.get(key) not in {None, ""}:
            args[key] = params[key]  # 可选筛选和翻页
    return args  # 给 searchLowestPriceTrain


def _train_detail_args(params: dict) -> dict:
    """作用：校验火车详情参数。
    输入：params 为查询参数。
    输出：上游参数。
    """
    needed = ("departureStationName", "arrivalStationName", "departureDate", "trainNum")  # 详情必填
    if any(not str(params.get(key) or "").strip() for key in needed):
        raise TripError(422, "INVALID_INPUT")  # 详情必须来自列表里的站名和车次
    return {key: params[key] for key in needed}  # 不传下单字段


def _hotel_search_args(params: dict) -> dict | None:
    """作用：校验酒店搜索参数。没给日期时先澄清。
    输入：params 为查询参数。
    输出：上游参数。缺日期时为空，表示需要澄清。
    """
    if params.get("queryId") and params.get("pageNum"):
        return {"queryId": params["queryId"], "pageNum": params["pageNum"]}  # 翻页只带快照
    if not str(params.get("cityName") or "").strip():
        raise TripError(422, "INVALID_INPUT")  # 首页必须有城市
    if not params.get("checkIn") or not params.get("checkOut"):
        return None  # 不默认今天
    args = {
        "cityName": params["cityName"],
        "checkIn": params["checkIn"],
        "checkOut": params["checkOut"],
        "adultNum": int(params.get("adultNum") or 2),
    }  # 首版人数口径
    for key in ("keyword", "poiName", "prices", "childNum"):
        if params.get(key) not in {None, ""}:
            args[key] = params[key]  # 可选筛选
    return args  # 给 tuniuHotelSearch


def _hotel_detail_args(params: dict) -> dict | None:
    """作用：校验酒店详情参数。
    输入：params 为查询参数。
    输出：上游参数。缺日期时为空。
    """
    if not params.get("hotelId") and not params.get("hotelName"):
        raise TripError(422, "INVALID_INPUT")  # 详情要有列表里的酒店
    if not params.get("checkIn") or not params.get("checkOut"):
        return None  # 不默认今天
    args = {"checkIn": params["checkIn"], "checkOut": params["checkOut"]}  # 日期
    if params.get("hotelId"):
        args["hotelId"] = params["hotelId"]  # 优先列表编号
    else:
        args["hotelName"] = params["hotelName"]  # 没有编号时用名称
    for key in ("roomNum", "adultNum", "childNum"):
        if params.get(key) not in {None, ""}:
            args[key] = params[key]  # 房数和人数
    return args  # 给 tuniuHotelDetail


def _normalize_train_search(payload: dict) -> dict:
    """作用：把火车列表收成统一条目。列表低价不等于席别成交价。
    输入：payload 为上游结果。
    输出：结果草稿。
    """
    rows = payload.get("data") or []  # 车次列表
    if payload.get("successCode") is False:
        return {"status": "unavailable", "warnings": ["BAD_RESPONSE"], "items": []}  # 业务失败
    if not rows:
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 没有匹配车次
    items = []  # 规范化列表
    for row in rows[:10]:
        prices = row.get("price") or {}  # 各席别标价
        fen_values = [fen for fen in (_yuan_to_fen(value) for value in prices.values()) if fen is not None]  # 有效标价
        lowest = min(fen_values) if fen_values else None  # 列表最低价
        items.append({
            "train_no": row.get("trainNum"),
            "from_station": row.get("departStationName"),
            "to_station": row.get("destStationName"),
            "depart_at": row.get("departureTime"),
            "arrive_at": row.get("arrivalTime"),
            "lowest_price_fen": lowest,
            "price_scope": "list_lowest" if lowest is not None else None,
            "seat_stock": None,  # 列表余票对象不直接当成可售结论
        })  # 隐藏下单字段
    warnings = ["LIST_LOWEST_NOT_SEAT_PRICE"]  # 提醒口径
    if payload.get("queryId"):
        warnings.append("HAS_MORE")  # 可继续翻页
    return {"status": "ok", "items": items, "warnings": warnings, "query_id": payload.get("queryId")}  # 成功列表


def _normalize_train_detail(payload: dict) -> dict:
    """作用：把火车详情收成席别、库存和价格。
    输入：payload 为上游结果。
    输出：结果草稿。
    """
    data = payload.get("data") or payload  # 详情对象
    info = data.get("trainInfo") or {}  # 车次信息
    seats = data.get("seatInfo") or []  # 席别
    if not info and not seats:
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 没有详情
    items = []  # 席别条目
    for seat in seats:
        stock = seat.get("leftNumber")  # 明确余票
        sold_out = stock == 0  # 只有明确 0 才标售罄
        items.append({
            "train_no": info.get("trainNum"),
            "from_station": info.get("departStationName"),
            "to_station": info.get("destStationName"),
            "seat_name": seat.get("seatName"),
            "price_fen": _yuan_to_fen(seat.get("price")),
            "seat_stock": stock if isinstance(stock, int) else None,
            "sold_out": True if sold_out else False if isinstance(stock, int) else None,
            "price_scope": "seat",
        })  # 不返回 resId
    return {"status": "ok" if items else "partial", "items": items, "warnings": []}  # 详情结果


def _normalize_hotel_search(payload: dict) -> dict:
    """作用：把酒店列表收成起价卡片。起价不是全程总价。
    输入：payload 为上游结果。
    输出：结果草稿。
    """
    rows = payload.get("hotels") or []  # 酒店列表
    if payload.get("success") is False:
        return {"status": "unavailable", "warnings": ["BAD_RESPONSE"], "items": []}  # 业务失败
    if not rows:
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 没有匹配酒店
    items = []  # 规范化列表
    for row in rows[:10]:
        items.append({
            "hotel_id": row.get("hotelId"),
            "name": row.get("hotelName"),
            "city": row.get("cityName"),
            "start_price_fen": _yuan_to_fen(row.get("lowestPrice")),
            "total_fen": None,  # 列表起价不能当全程总价
            "price_scope": None,  # 口径待详情确认
        })
    return {"status": "partial", "items": items, "warnings": ["PRICE_SCOPE_UNKNOWN"], "query_id": payload.get("queryId")}  # 起价待核


def _normalize_hotel_detail(payload: dict) -> dict:
    """作用：从详情里找出可核对口径的房价。隐藏预订参数。
    输入：payload 为上游结果。
    输出：结果草稿。
    """
    rooms = payload.get("roomTypes") or []  # 房型
    items = []  # 报价条目
    for room in rooms:
        for plan in room.get("ratePlans") or []:
            stock = plan.get("count")  # 明确库存
            items.append({
                "hotel_id": payload.get("hotelId"),
                "name": payload.get("hotelName"),
                "room_name": room.get("roomTypeName"),
                "rate_name": plan.get("ratePlanName"),
                "total_fen": _yuan_to_fen(plan.get("rmbPrices")),
                "price_scope": "rate_plan",
                "seat_stock": stock if isinstance(stock, int) else None,
                "sold_out": True if stock == 0 else False if isinstance(stock, int) else None,
            })  # 不返回 preBookParam
    if not items:
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 没有可售报价
    missing = any(item["total_fen"] is None for item in items)  # 有的报价缺价
    return {"status": "partial" if missing else "ok", "items": items, "warnings": ["PRICE_SCOPE_UNKNOWN"] if missing else []}  # 详情结果


def call_tuniu(runtime, owner_id, operation: str, params: dict) -> dict:
    """作用：按操作调用途牛只读工具并规范化。
    输入：runtime、owner_id、operation 为 train 或 hotel、params 为规范参数。
    输出：结果草稿。未连接、限流和故障分开返回。
    """
    try:
        if operation == "train" and params.get("trainNum"):
            payload = _call_tool(runtime, owner_id, "train", "queryTrainDetail", _train_detail_args(params))  # 详情
            return _normalize_train_detail(payload)  # 席别口径
        if operation == "train":
            payload = _call_tool(runtime, owner_id, "train", "searchLowestPriceTrain", _train_search_args(params))  # 列表
            return _normalize_train_search(payload)  # 列表低价
        if operation == "hotel" and (params.get("hotelId") or params.get("hotelName")):
            args = _hotel_detail_args(params)  # 详情参数
            if args is None:
                return {"status": "empty", "warnings": ["NEED_DATES"], "items": []}  # 先澄清日期
            payload = _call_tool(runtime, owner_id, "hotel", "tuniuHotelDetail", args)  # 详情
            return _normalize_hotel_detail(payload)  # 隐藏预订参数
        if operation == "hotel":
            args = _hotel_search_args(params)  # 搜索参数
            if args is None:
                return {"status": "empty", "warnings": ["NEED_DATES"], "items": []}  # 先澄清日期
            payload = _call_tool(runtime, owner_id, "hotel", "tuniuHotelSearch", args)  # 列表
            return _normalize_hotel_search(payload)  # 起价待核
        return {"status": "unavailable", "warnings": ["UNKNOWN_OPERATION"], "items": []}  # 其他操作
    except TripError as exc:
        if exc.code == "AUTH_REQUIRED":
            return {"status": "not_connected", "warnings": ["AUTH_REQUIRED"], "items": []}  # 未连接或需重新授权
        if exc.status == 429 or exc.code == "QUOTA":
            return {"status": "rate_limited", "warnings": ["QUOTA"], "items": []}  # 限流
        if exc.code == "UPSTREAM_TIMEOUT":
            return {"status": "timeout", "warnings": ["UPSTREAM_TIMEOUT"], "items": []}  # 超时
        if exc.code == "TOOL_BLOCKED":
            raise  # 名单外工具继续阻断
        log.info("tuniu lookup failed category=%s", exc.code)  # 脱敏
        return {"status": "unavailable", "warnings": [exc.code], "items": []}  # 上游故障
