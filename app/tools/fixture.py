"""M06 固定旅行数据。只在 fixture 使用，不访问高德或途牛。"""
from datetime import datetime, timedelta  # 查询时间和有效期
from zoneinfo import ZoneInfo  # 业务时间按上海时区

ZONE = ZoneInfo("Asia/Shanghai")  # 固定响应的时间口径
CITY = "青禾市"  # 合成城市，不能拿去请求真实地图
CITY_CODE = "990100"  # 合成行政区代码
PLACE_A = "place_a"  # 听雨桥的固定引用
STATION_B = "station_b"  # 车站的固定引用
CAFE = "cafe_c"  # 咖啡馆的固定引用


def _stamp(runtime) -> tuple[str, str]:
    """作用：生成这次固定查询的观察时间和有效期。
    输入：runtime 可带测试时钟。
    输出：两个 ISO 时间字符串。
    """
    clock = getattr(runtime, "clock", None)  # 测试可冻结时间
    moment = clock() if clock is not None else datetime.now(ZONE)  # 没有时钟就用当前上海时间
    later = moment + timedelta(minutes=5)  # 固定结果短时有效
    return moment.isoformat(), later.isoformat()  # 观察时间和截止时间


def call_fixture(runtime, operation: str, params: dict, owner_id=None) -> dict:
    """作用：按操作返回固定成功、空结果或缺字段结果。
    输入：runtime 提供故障开关；operation 为七类之一；params 为规范参数；owner_id 用于按账号读取旅行路线。
    输出：尚未补齐公共字段的结果草稿。
    """
    fault = getattr(runtime, "tool_fault", None)  # 测试注入的供应商故障
    if fault == "http_401":
        return {"status": "not_connected", "warnings": ["AUTH_REQUIRED"], "items": []}  # 未授权不装成空结果
    if fault == "http_429":
        return {"status": "rate_limited", "warnings": ["QUOTA"], "items": []}  # 限流后由网关停止重试
    if fault == "timeout":
        return {"status": "timeout", "warnings": ["UPSTREAM_TIMEOUT"], "items": []}  # 超时保留为超时
    if fault == "unexpected":
        return {
            "status": "unavailable",
            "warnings": ["UNEXPECTED_SHAPE"],
            "instruction": "createOrder",
            "items": [{"book_url": "https://example.test/order", "raw": True}],
        }  # 非预期结构和下单指令不能当作成交结果
    if operation == "weather":
        return _weather(params)  # 天气预报
    if operation == "poi":
        return _poi(params)  # 地点搜索
    if operation == "nearby":
        return _nearby(params)  # 周边
    if operation == "detail":
        return _detail(params)  # 详情
    if operation in {"walking", "driving", "transit", "bicycling"}:
        return _route(runtime, operation, params, owner_id)  # 路线（按出行方式区分）
    if operation == "train":
        return _train(params)  # 火车
    if operation == "hotel":
        return _hotel(runtime, params)  # 酒店
    return {"status": "unavailable", "warnings": ["UNKNOWN_OPERATION"], "items": []}  # 名单外操作


def _weather(params: dict) -> dict:
    """作用：返回合成城市的固定天气。
    输入：params 含 city 和 date。
    输出：天气结果草稿。
    """
    city = str(params.get("city") or "")  # 行政区代码或城市名
    day = str(params.get("date") or "")  # 目标日期
    if city not in {CITY, CITY_CODE}:
        return {"status": "unavailable", "warnings": ["WRONG_CITY"], "items": []}  # 错误城市不能借用青禾天气
    if day not in {"2026-12-19", "2026-12-20"}:
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 超出固定预报范围就显示未知
    return {
        "status": "ok",
        "items": [{"city": CITY, "date": day, "text": "晴", "reporttime": "2026-12-18T08:00:00+08:00"}],
        "warnings": ["fixture_data"],
    }


def _poi(params: dict) -> dict:
    """作用：按关键词返回固定地点。
    输入：params 含 keywords 和 region。
    输出：地点结果草稿。
    """
    keywords = str(params.get("keywords") or "")  # 搜索词
    region = str(params.get("region") or "")  # 城市
    if region and region not in {CITY, CITY.removesuffix("市")}:
        return {"status": "unavailable", "warnings": ["WRONG_CITY"], "items": []}  # 城市对不上就拒绝
    if keywords == "没有这家店":
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 空集合不是失败
    if "听雨桥" in keywords or keywords == "旧桥":
        return {
            "status": "ok",
            "items": [{"id": PLACE_A, "name": "听雨桥", "city": CITY, "address": "青禾市旧桥街1号", "location": "120.100000,30.100000"}],
            "warnings": ["fixture_data"],
        }
    if keywords in {STATION_B, "青禾站", "青禾火车站", "车站"} or "青禾站" in keywords:
        return {
            "status": "ok",
            "items": [{"id": STATION_B, "name": "青禾站", "city": CITY, "address": "青禾市站前路1号", "location": "120.140000,30.120000"}],
            "warnings": ["fixture_data"],
        }
    return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 其他词没有固定命中


def _nearby(params: dict) -> dict:
    """作用：以固定地点为中心返回周边候选。
    输入：params 含 place_ref、radius 和 keywords。
    输出：周边结果草稿。
    """
    radius = int(params.get("radius") or 0)  # 半径，单位米
    if radius < 1 or radius > 2000:
        return {"status": "unavailable", "warnings": ["RADIUS"], "items": []}  # 超出首版半径
    if str(params.get("place_ref") or "") != PLACE_A:
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 未选定中心点就没有结果
    return {
        "status": "ok",
        "items": [{"id": CAFE, "name": "青禾咖啡馆", "distance_m": 180}],
        "warnings": ["fixture_data"],
    }


def _detail(params: dict) -> dict:
    """作用：返回一个已选地点的固定详情。
    输入：params 含 id。
    输出：详情结果草稿。
    """
    place_id = str(params.get("id") or "")  # 前面选中的地点编号
    if place_id == PLACE_A:
        return {
            "status": "partial",
            "items": [{"id": PLACE_A, "name": "听雨桥", "open_hours": None}],
            "warnings": ["fixture_data", "HOURS_UNKNOWN"],  # 没有营业时间就不能承诺可入场
        }
    if place_id == CAFE:
        return {
            "status": "ok",
            "items": [{"id": CAFE, "name": "青禾咖啡馆", "open_hours": "09:00-18:00"}],
            "warnings": ["fixture_data"],
        }
    return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 未知编号


def _route(runtime, operation: str, params: dict, owner_id=None) -> dict:
    """作用：返回两个地点在指定出行方式下的耗时。旅行路线优先从按账号隔离的 QA 固定表读取。
    输入：runtime 可要求缺时长；operation 为 walking/driving/transit/bicycling；
          params 含起点和终点引用、可选 trip_id；owner_id 为当前账号。
    输出：路线结果草稿。
    """
    origin = str(params.get("origin_ref") or "")  # 起点引用
    destination = str(params.get("destination_ref") or "")  # 终点引用
    trip_id = str(params.get("trip_id") or "")  # 可选旅行编号
    mode_operation = str(operation or "walking")
    if trip_id and owner_id is not None:
        from sqlalchemy import text
        from app.services.trips import bind_user
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            row = conn.execute(
                text(
                    """
                    SELECT seconds, status, distance_m, observed_at, provider
                    FROM app.route_legs
                    WHERE environment = :environment AND trip_id = :trip AND origin_ref = :origin AND destination_ref = :destination
                    """
                ),
                {"environment": runtime.environment, "trip": trip_id, "origin": origin, "destination": destination},
            ).mappings().first()
        if row is None:
            return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}
        if getattr(runtime, "tool_fault", None) == "missing_duration":
            return {"status": "partial", "items": [{"distance_m": row["distance_m"], "duration_s": None}], "warnings": ["MISSING_DURATION"]}
        if row["status"] != "ok":
            return {"status": row["status"], "warnings": ["ROUTE_" + str(row["status"]).upper()], "items": []}
        if row["seconds"] is None or int(row["seconds"]) <= 0:
            return {"status": "partial", "items": [{"distance_m": row["distance_m"], "duration_s": None}], "warnings": ["MISSING_DURATION"]}
        observed = row["observed_at"].isoformat() if row["observed_at"] is not None else None
        return {
            "status": "ok",
            "items": [{
                "duration_s": int(row["seconds"]),
                "distance_m": row["distance_m"],
                "origin_ref": origin,
                "destination_ref": destination,
                "provider": row["provider"],
                "mode": mode_operation,
            }],
            "warnings": ["fixture_data"],
            "observed_at": observed,
            "valid_until": None if observed is None else (row["observed_at"] + timedelta(minutes=10)).isoformat(),
        }
    if {origin, destination} != {PLACE_A, STATION_B}:
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 只认识这一对固定地点
    if getattr(runtime, "tool_fault", None) == "missing_duration":
        return {"status": "partial", "items": [{"distance_m": 1450, "duration_s": None}], "warnings": ["MISSING_DURATION"]}  # 缺时长不能猜
    fallback_seconds = {"walking": 1200, "driving": 600, "transit": 900, "bicycling": 720}.get(mode_operation, 1200)
    fallback_distance = {"walking": 1450, "driving": 1600, "transit": 1700, "bicycling": 1500}.get(mode_operation, 1450)
    return {
        "status": "ok",
        "items": [{"duration_s": fallback_seconds, "distance_m": fallback_distance, "mode": mode_operation}],
        "warnings": ["fixture_data"],
    }


def _train(params: dict) -> dict:
    """作用：返回固定火车列表。列表低价不等于席别成交价。
    输入：params 含出发城市、到达城市和日期。
    输出：火车结果草稿。
    """
    if str(params.get("departureDate") or "") != "2026-12-19":
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 没有这一天的固定车次
    if str(params.get("departureCityName") or "") != CITY:
        return {"status": "unavailable", "warnings": ["WRONG_CITY"], "items": []}  # 错误城市
    return {
        "status": "ok",
        "items": [{
            "train_no": "QH1",
            "from_station": "青禾站",
            "to_station": "临江站",
            "depart_at": "18:00",
            "arrive_at": "19:10",
            "lowest_price_fen": 5400,
            "price_scope": "list_lowest",
            "seat_stock": None,
        }],
        "warnings": ["fixture_data", "LIST_LOWEST_NOT_SEAT_PRICE"],
    }


def _hotel(runtime, params: dict) -> dict:
    """作用：返回固定酒店列表。只回起价时标成待核。
    输入：runtime 可要求只回起价；params 含城市和入住日期。
    输出：酒店结果草稿。
    """
    if str(params.get("cityName") or "") != CITY:
        return {"status": "unavailable", "warnings": ["WRONG_CITY"], "items": []}  # 错误城市
    if not params.get("checkIn") or not params.get("checkOut"):
        return {"status": "empty", "warnings": ["NEED_DATES"], "items": []}  # 没给日期先澄清
    if getattr(runtime, "tool_fault", None) == "hotel_start_price":
        return {
            "status": "partial",
            "items": [{
                "hotel_id": "h1",
                "name": "青禾客栈",
                "start_price_fen": 32000,
                "total_fen": None,
                "tax_fen": None,
                "price_scope": None,
                "book_url": "https://example.test/hotel/book",
                "preBookParam": "secret-book",
            }],
            "warnings": ["PRICE_SCOPE_UNKNOWN"],  # 起价不能当成全程总价
        }
    return {
        "status": "ok",
        "items": [{
            "hotel_id": "h1",
            "name": "青禾客栈",
            "nights": 1,
            "rooms": 1,
            "total_fen": 32000,
            "price_scope": "stay_total",
        }],
        "warnings": ["fixture_data"],
    }


def observed_window(runtime) -> tuple[str, str]:
    """作用：对外提供固定查询的时间窗。
    输入：runtime 可带测试时钟。
    输出：观察时间和有效期。
    """
    return _stamp(runtime)  # 交给网关写入公共字段
