"""高德 REST 只读适配器。只有 live 才会发请求，密钥不写进结果。"""
import httpx  # 向固定主机发送 HTTPS 请求

from app.core.net import transmit  # 发请求前检查档位和主机白名单

ORIGIN = "https://restapi.amap.com"  # 配置锁定的高德 REST 主机
PATHS = {
    "weather": "/v3/weather/weatherInfo",  # 天气
    "poi": "/v5/place/text",  # 地点
    "nearby": "/v5/place/around",  # 周边
    "detail": "/v5/place/detail",  # 详情
    "walking": "/v5/direction/walking",  # 步行
    "driving": "/v3/direction/driving",  # 驾车
    "transit": "/v3/direction/transit/integrated",  # 公交/地铁
    "bicycling": "/v4/direction/bicycling",  # 骑行
}


def call_amap(runtime, operation: str, params: dict) -> dict:
    """作用：按操作调用高德 REST，并收成统一草稿。
    输入：runtime 含档位和地图密钥；operation 为五类之一；params 为规范参数。
    输出：结果草稿。失败时返回 timeout 或 unavailable。
    """
    if operation not in PATHS:
        return {"status": "unavailable", "warnings": ["UNKNOWN_OPERATION"], "items": []}  # 高德适配器不处理火车酒店
    key = getattr(runtime, "map_key", "")  # 密钥只在进程内使用
    if not key:
        return {"status": "not_connected", "warnings": ["AUTH_REQUIRED"], "items": []}  # 没有 Key 就视为未连接
    query = _query(operation, params)  # 转成高德参数
    query["key"] = key  # 最后一步才注入密钥
    url = ORIGIN + PATHS[operation]  # 完整地址只在发送前出现
    transmit(url, runtime.profile)  # fixture 到这里会被离线边界拦住
    try:
        response = httpx.get(url, params=query, timeout=8.0)  # 供应商请求最多 8 秒
    except httpx.TimeoutException:
        return {"status": "timeout", "warnings": ["UPSTREAM_TIMEOUT"], "items": []}  # 超时不改走 MCP
    except httpx.HTTPError:
        return {"status": "unavailable", "warnings": ["BAD_RESPONSE"], "items": []}  # 网络失败不装成空结果
    if response.status_code == 401:
        return {"status": "not_connected", "warnings": ["AUTH_REQUIRED"], "items": []}  # 未授权
    if response.status_code == 429:
        return {"status": "rate_limited", "warnings": ["QUOTA"], "items": []}  # 限流
    if response.status_code != 200:
        return {"status": "unavailable", "warnings": ["BAD_RESPONSE"], "items": []}  # 其他 HTTP 失败
    try:
        payload = response.json()  # 业务正文
    except ValueError:
        return {"status": "unavailable", "warnings": ["BAD_RESPONSE"], "items": []}  # 不是 JSON
    return _normalize(operation, params, payload)  # 校验业务字段后再返回


def _query(operation: str, params: dict) -> dict:
    """作用：把规范参数映射成高德查询参数。
    输入：operation 为操作；params 为规范参数。
    输出：高德查询字典，不含密钥。
    """
    if operation == "weather":
        extensions = str(params.get("extensions") or "all")  # 默认取预报
        return {"city": str(params.get("city") or ""), "extensions": extensions}  # city 使用 adcode
    if operation == "poi":
        return {
            "keywords": str(params.get("keywords") or ""),
            "region": str(params.get("region") or ""),
            "city_limit": "true",
            "page_size": "10",
            "show_fields": "business,indoor",
        }  # 限制在指定城市，多取一些候选并带回营业/评分字段供规划使用
    if operation == "nearby":
        return {
            "location": str(params.get("location") or ""),
            "radius": str(params.get("radius") or ""),
            "keywords": str(params.get("keywords") or ""),
            "page_size": "12",
            "show_fields": "business,indoor",
        }  # 经度在前；带回评分、营业时间和室内标记供附近路线规划使用
    if operation == "detail":
        return {"id": str(params.get("id") or "")}  # 一次一个地点
    if operation == "transit":
        city = str(params.get("city") or "")
        return {
            "origin": str(params.get("origin") or ""),
            "destination": str(params.get("destination") or ""),
            "city": city,
            "cityd": str(params.get("cityd") or city),
            "show_fields": "cost",
        }  # 公交/地铁按城市查询
    if operation == "driving":
        return {
            "origin": str(params.get("origin") or ""),
            "destination": str(params.get("destination") or ""),
            "extensions": "all",
            "show_fields": "cost",
        }  # 驾车耗时和距离
    if operation == "bicycling":
        return {
            "origin": str(params.get("origin") or ""),
            "destination": str(params.get("destination") or ""),
        }  # 骑行耗时和距离
    return {
        "origin": str(params.get("origin") or ""),
        "destination": str(params.get("destination") or ""),
        "show_fields": "cost",
    }  # 步行要读耗时和距离


def _normalize(operation: str, params: dict, payload: dict) -> dict:
    """作用：校验高德业务状态并抽出必要字段。
    输入：operation、params 为本次查询；payload 为上游 JSON。
    输出：结果草稿。
    """
    if str(payload.get("status")) != "1":
        info = str(payload.get("infocode") or payload.get("info") or "BAD_RESPONSE")
        return {"status": "unavailable", "warnings": ["BAD_RESPONSE", info], "items": []}  # 业务失败，记下高德错误码不记下密钥
    if operation == "weather":
        return _weather(params, payload)  # 按目标日期匹配预报
    if operation == "walking":
        return _walking(payload)  # 读取秒和米
    if operation in {"driving", "transit", "bicycling"}:
        return _route_mode(operation, payload)  # 按对应方式读取秒和米
    pois = payload.get("pois") or []  # 地点列表
    if not pois:
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 没有匹配项
    items = []  # 裁剪后的地点
    for poi in pois[:12]:
        row = {
            "id": poi.get("id"),
            "name": poi.get("name"),
            "city": poi.get("cityname") or poi.get("pname"),
            "address": poi.get("address"),
        }  # 只保留展示需要的字段
        if poi.get("location"):
            row["location"] = str(poi.get("location"))  # 经纬度用于周边和步行，不参与下单
        if poi.get("type"):
            row["type"] = str(poi.get("type"))  # 类型用于规划时的室内/户外和兴趣判断
        if poi.get("adname"):
            row["district"] = str(poi.get("adname"))
        distance = poi.get("distance")
        if distance not in {None, ""}:
            try:
                row["distance_m"] = int(float(distance))  # 周边距离，高德按米返回
            except (TypeError, ValueError):
                pass
        business = poi.get("business") if isinstance(poi.get("business"), dict) else {}
        if not business and isinstance(poi.get("biz_ext"), dict):
            business = poi["biz_ext"]
        rating = business.get("rating")
        if rating not in {None, ""}:
            try:
                row["rating"] = round(float(rating), 1)
            except (TypeError, ValueError):
                pass
        cost = business.get("cost")
        if cost not in {None, ""}:
            try:
                row["avg_cost"] = round(float(cost), 1)
            except (TypeError, ValueError):
                pass
        open_hours = business.get("opentime_today") or business.get("opentime2") or business.get("open_time") or poi.get("open_hours")
        if open_hours not in {None, ""}:
            row["open_hours"] = str(open_hours)  # 有营业时间就带上，没有保持未知
        tag = business.get("tag")
        if tag:
            row["tags"] = str(tag)
        if poi.get("indoor_map"):
            row["indoor"] = True
        items.append(row)
    return {"status": "ok", "warnings": [], "items": items}  # 地点类成功


def _weather(params: dict, payload: dict) -> dict:
    """作用：从预报里找出目标日期。
    输入：params 含 date；payload 为天气响应。
    输出：命中、空结果或实况。
    """
    day = str(params.get("date") or "")  # 目标日期
    forecasts = payload.get("forecasts") or []  # 预报列表
    if not forecasts:
        lives = payload.get("lives") or []  # 没有预报时退回实况
        if not lives:
            return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 没有天气
        live = lives[0]  # 实况只有一条
        return {"status": "ok", "warnings": [], "items": [{"city": live.get("city"), "text": live.get("weather"), "reporttime": live.get("reporttime")}]}
    casts = forecasts[0].get("casts") or []  # 逐日预报
    for cast in casts:
        if str(cast.get("date") or "") == day:
            return {
                "status": "ok",
                "warnings": [],
                "items": [{
                    "city": forecasts[0].get("city"),
                    "date": day,
                    "text": cast.get("dayweather"),
                    "night_text": cast.get("nightweather"),
                    "day_temp": cast.get("daytemp"),
                    "night_temp": cast.get("nighttemp"),
                    "day_wind": cast.get("daywind"),
                    "day_power": cast.get("daypower"),
                    "reporttime": forecasts[0].get("reporttime"),
                }],
            }  # 目标日落在预报内，带上温度和风力供行程规划使用
    return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 预报不覆盖目标日就显示未知


def _walking(payload: dict) -> dict:
    """作用：读取步行方案的总耗时和距离。
    输入：payload 为步行响应。
    输出：成功或缺时长的部分结果。
    """
    paths = ((payload.get("route") or {}).get("paths") or [])  # 方案列表
    if not paths:
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}  # 没有路线
    path = paths[0]  # 取第一条方案
    distance = path.get("distance")  # 米
    duration = ((path.get("cost") or {}).get("duration"))  # 秒
    if duration in {None, ""}:
        return {"status": "partial", "warnings": ["MISSING_DURATION"], "items": [{"distance_m": distance, "duration_s": None}]}  # 缺时长不猜
    return {"status": "ok", "warnings": [], "items": [{"duration_s": int(duration), "distance_m": int(distance)}]}  # 单位保持秒和米


def _duration_value(value) -> int | None:
    if value in {None, ""}:
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _route_mode(operation: str, payload: dict) -> dict:
    """作用：读取驾车、公交/地铁或骑行方案的总耗时和距离。
    输入：operation 为路线方式；payload 为高德响应。
    输出：成功、缺时长或空路线草稿。
    """
    distance = None
    duration = None
    warnings = []
    if operation == "driving":
        paths = ((payload.get("route") or {}).get("paths") or [])
        if paths:
            path = paths[0]
            distance = path.get("distance")
            duration = _duration_value(path.get("duration"))
            if duration is None:
                duration = _duration_value((path.get("cost") or {}).get("duration"))
    elif operation == "transit":
        transits = ((payload.get("route") or {}).get("transits") or [])
        if transits:
            transit = transits[0]
            distance = transit.get("distance")
            duration = _duration_value(transit.get("duration"))
    else:
        paths = ((payload.get("data") or {}).get("paths") or [])
        if paths:
            path = paths[0]
            distance = path.get("distance")
            duration = _duration_value(path.get("duration"))
            if duration is None:
                duration = _duration_value((path.get("cost") or {}).get("duration"))
    if duration is None and distance is None:
        return {"status": "empty", "warnings": ["NO_MATCH"], "items": []}
    distance_int = _duration_value(distance)
    if duration is None or duration <= 0:
        warnings.append("MISSING_DURATION")
        return {"status": "partial", "warnings": warnings, "items": [{"distance_m": distance_int, "duration_s": None, "mode": operation}]}
    if distance_int is None:
        warnings.append("MISSING_DISTANCE")
    return {"status": "ok", "warnings": warnings, "items": [{"duration_s": duration, "distance_m": distance_int, "mode": operation}]}
