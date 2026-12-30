"""共享的行程时间、路程与重排评估服务。

所有改行程入口（Agent 工具、旧循环、草案确认和直接 API）都调用这里。
本模块只做只读模拟和候选计算，不写提案、不写正式版本；路线证据通过现有
工具网关在事务外获取，且从不信任模型或客户端传入的耗时。
"""
from __future__ import annotations

import copy
import re
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.agents.planner import schedule
from app.services.plan_time import clock_minutes, format_clock, sort_activities

ZONE = ZoneInfo("Asia/Shanghai")
DEFAULT_ANCHOR_BUFFER_S = 900
MAX_ROUTE_LOOKUPS = 16
CLOCK_RE = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d", flags=re.ASCII)
TRAIN_RE = re.compile(r"(?:列车|高铁|动车|火车|车次|(?:^|[^A-Za-z0-9])[GDCZTKLSY]\d{1,4}(?:次)?(?![0-9]))")
RETURN_RE = re.compile(r"(返程|回程|最晚到站)")
STATION_RE = re.compile(r"(车站|火车站|高铁站|动车站|机场)")

MODE_ALIASES = {
    "walk": "walk",
    "walking": "walk",
    "foot": "walk",
    "步行": "walk",
    "走路": "walk",
    "drive": "drive",
    "driving": "drive",
    "car": "drive",
    "taxi": "drive",
    "驾车": "drive",
    "开车": "drive",
    "打车": "drive",
    "出租": "drive",
    "transit": "transit",
    "public": "transit",
    "bus": "transit",
    "metro": "transit",
    "subway": "transit",
    "公交": "transit",
    "地铁": "transit",
    "公共交通": "transit",
    "bike": "bike",
    "bicycle": "bike",
    "bicycling": "bike",
    "cycling": "bike",
    "骑行": "bike",
    "单车": "bike",
}
MODE_OPERATION = {
    "walk": "walking",
    "drive": "driving",
    "transit": "transit",
    "bike": "bicycling",
}
MODE_LABEL = {
    "walk": "步行",
    "drive": "驾车",
    "transit": "公共交通",
    "bike": "骑行",
}
MODE_BY_OPERATION = {value: key for key, value in MODE_OPERATION.items()}


def _normalize_mode(value) -> str:
    raw = str(value or "walk").strip().lower()
    if not raw:
        raw = "walk"
    return MODE_ALIASES.get(raw, raw)


class ConvertError(Exception):
    """活动无法规范化为单日时间线。"""

    def __init__(self, code: str, activity_id: str = ""):
        super().__init__(code)
        self.code = code
        self.activity_id = activity_id


def _now(runtime) -> datetime:
    clock = getattr(runtime, "clock", None)
    moment = clock() if callable(clock) else datetime.now(ZONE)
    if not isinstance(moment, datetime):
        moment = datetime.now(ZONE)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZONE)
    return moment


def _parse_dt(value, fallback_tz=ZONE) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=fallback_tz)
    return moment


def _clock_text(seconds: int) -> str:
    value = int(seconds) % schedule.DAY
    return f"{value // 3600:02d}:{(value // 60) % 60:02d}"


def _minutes_text(seconds: int | None) -> str:
    if seconds is None:
        return ""
    total = (int(seconds) + 59) // 60
    if total < 60:
        return f"{total} 分钟"
    hours, minutes = divmod(total, 60)
    return f"{hours} 小时" + (f" {minutes} 分钟" if minutes else "")


def _parse_clock(value) -> int | None:
    """把 HH:MM 解析成当日秒数（与 schedule 引擎单位一致）。"""
    text = str(value or "").strip()
    if not CLOCK_RE.fullmatch(text):
        return None
    hours, minutes = text.split(":")
    return int(hours) * 3600 + int(minutes) * 60


def _coords_text(value) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, dict):
        lng = value.get("lng", value.get("longitude"))
        lat = value.get("lat", value.get("latitude"))
        if lng is not None and lat is not None:
            return f"{lng},{lat}"
        return ""
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return f"{value[0]},{value[1]}"
    text = str(value).strip()
    parts = [part.strip() for part in text.split(",")]
    if len(parts) == 2 and all(parts):
        return ",".join(parts)
    return ""


def _fixed_reason(act: dict) -> str:
    if str(act.get("status") or "") == "visited":
        return "visited"
    kind = _activity_kind(act)
    if kind == "return":
        return "return_anchor"
    if kind == "train":
        return "transport"
    if act.get("locked"):
        return "locked"
    if act.get("reservation"):
        return "reservation"
    return ""


LODGING_KINDS = {"lodging", "hotel", "stay", "accommodation"}


def _is_lodging(act: dict) -> bool:
    """酒店/住宿：住宿期间单独记录，时间线里只放实际入住动作。"""
    explicit = str(act.get("kind") or "").strip().lower()
    if explicit in LODGING_KINDS:
        return True
    if act.get("lodging") is True or act.get("hotel_id"):
        return True
    return any(act.get(key) not in (None, "") for key in ("check_in", "checkIn", "check_out", "checkOut"))


def _activity_crosses_day(act: dict, day: int | None = None) -> bool:
    start_day = int(day if day is not None else act.get("day") or 1)
    try:
        end_day = int(act.get("end_day") or start_day)
    except (TypeError, ValueError):
        end_day = start_day
    return end_day > start_day


def _lodging_cross_day(act: dict, day: int | None = None) -> bool:
    if _activity_crosses_day(act, day):
        return True
    check_in = str(act.get("check_in") or act.get("checkIn") or "").strip()
    check_out = str(act.get("check_out") or act.get("checkOut") or "").strip()
    return bool(check_in and check_out and check_out > check_in)


def _activity_kind(act: dict) -> str:
    explicit = str(act.get("kind") or "").strip().lower()
    if explicit in {"visit", "train", "milestone", "return"}:
        return explicit
    if explicit in LODGING_KINDS:
        # 入住动作按点事件/里程碑参与时间线，不把整晚住宿当作连续游览段。
        return "milestone"
    name = str(act.get("name") or "")
    place = str(act.get("place") or "")
    text = f"{name} {place}"
    if act.get("is_return") or act.get("return_anchor") or RETURN_RE.search(text) or (
        STATION_RE.search(text) and (act.get("locked") or act.get("reservation"))
    ):
        return "return"
    if str(act.get("mode") or "").lower() == "train" or TRAIN_RE.search(name) or TRAIN_RE.search(place):
        return "train"
    return "visit"


def _is_fixed(act: dict) -> bool:
    return bool(_fixed_reason(act))


GEO_FIELDS = (
    "location", "lnglat", "coords", "coordinates",
    "poi_ref", "place_ref", "ref", "route_ref", "entry_ref", "exit_ref",
    "from_ref", "to_ref", "from_location", "to_location",
)


def _has_explicit_geo(act: dict) -> bool:
    for key in GEO_FIELDS:
        value = act.get(key)
        if value not in (None, "", [], {}):
            return True
    return False


def _has_geo_field(act: dict) -> bool:
    """活动显式声明了地点引用字段，即使值为空也说明需要按严格地点证据检查。"""
    return any(key in act for key in GEO_FIELDS)


def _has_place_name(act: dict) -> bool:
    return bool(str(act.get("place") or act.get("name") or "").strip())


def _trip_has_route_legs(runtime, owner_id, trip_id) -> bool:
    if trip_id is None or getattr(runtime, "engine", None) is None:
        return False
    try:
        from sqlalchemy import text

        from app.services.trips import bind_user

        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            count = conn.execute(
                text(
                    "SELECT count(*) FROM app.route_legs WHERE environment = :environment AND trip_id = :trip"
                ),
                {"environment": runtime.environment, "trip": trip_id},
            ).scalar_one()
        return int(count or 0) > 0
    except Exception:
        return False


def _geo_mode(runtime, owner_id, trip_id, activities: list[dict]) -> bool:
    """决定是否启用严格路程证据检查。

    fixture 里旧样例和早期计划只有 place 名称、没有可信坐标/引用，也没有路线表；
    这些历史数据继续按兼容模式只检查时间重叠，避免把旧样例的未知路程一概当作阻断。
    一旦活动带可信坐标/地点引用、路线表已存在，或运行在 live 档位，就严格检查每一段路程。
    """
    if any(_has_explicit_geo(act) or _has_geo_field(act) for act in activities):
        return True
    if str(getattr(runtime, "profile", "fixture")) == "live":
        return any(_has_place_name(act) for act in activities)
    return _trip_has_route_legs(runtime, owner_id, trip_id)


def _endpoint(act: dict, role: str) -> dict:
    """生成进出点标识和路程查询引用。

    role=entry 表示到达/登上本站的点，role=exit 表示离开/下车后的点。
    名称相同不产生相同 point；只有相同可信引用或相同坐标才视为同一地点。
    """
    kind = _activity_kind(act)
    act_id = str(act.get("id") or "")
    if kind == "train":
        prefix = "from_" if role == "entry" else "to_"
        location = _coords_text(act.get(prefix + "location"))
        if not location:
            location = _coords_text(act.get(role + "_location"))
        place = str(act.get("place") or "")
        station_name = str(act.get(prefix + "station") or act.get(prefix + "name") or "").strip()
        if not station_name and "→" in place:
            parts = [part.strip() for part in place.split("→") if part.strip()]
            if parts:
                station_name = parts[0] if role == "entry" else parts[-1]
        explicit = act.get(prefix + "ref") or act.get(prefix + "poi_ref") or act.get(prefix + "station_ref")
        route_ref = act.get(prefix + "route_ref") or explicit or f"{act_id}:{'from' if role == 'entry' else 'to'}"
        if location:
            point = f"coord:{location}"
        elif explicit:
            point = f"ref:{explicit}"
        else:
            point = f"act:{act_id}:{'from' if role == 'entry' else 'to'}"
        return {
            "point": str(point),
            "route_ref": str(route_ref),
            "location": location,
            "name": station_name or str(act.get("name") or ""),
        }
    location = _coords_text(act.get("location")) or _coords_text(act.get("lnglat")) or _coords_text(act.get("coords"))
    explicit = act.get("poi_ref") or act.get("place_ref") or act.get("ref")
    route_ref = act.get("route_ref") or act.get("ref") or act.get("poi_ref") or act.get("place_ref") or act_id
    if location:
        point = f"coord:{location}"
    elif explicit:
        point = f"ref:{explicit}"
    else:
        point = f"act:{act_id}"
    return {
        "point": str(point),
        "route_ref": str(route_ref),
        "location": location,
        "name": str(act.get("place") or act.get("name") or ""),
    }


def _build_stop(act: dict, day: int, *, default_buffer_s: int, legacy: bool) -> tuple[schedule.Stop, dict]:
    act_id = str(act.get("id") or "")
    if not act_id.strip():
        raise ConvertError("BAD_STOP", act_id)
    start_s = _parse_clock(act.get("start"))
    if start_s is None:
        raise ConvertError("INVALID_CLOCK", act_id)
    end_raw = act.get("end")
    if end_raw in (None, ""):
        end_raw = act.get("start")
    end_s = _parse_clock(end_raw)
    if end_s is None:
        raise ConvertError("INVALID_CLOCK", act_id)
    end_day = int(act.get("end_day") or day)
    lodging = _is_lodging(act)
    if lodging and end_day > day:
        # 跨夜住宿：原始 end 是退房时间，不是入住动作时长；时间线只保留入住动作。
        checkin_s = None
        if act.get("checkin_duration_min") is not None or act.get("checkin_min") is not None:
            try:
                checkin_s = int(act.get("checkin_duration_min", act.get("checkin_min"))) * 60
            except (TypeError, ValueError):
                raise ConvertError("INVALID_DURATION", act_id)
        elif act.get("checkin_duration_s") is not None:
            try:
                checkin_s = int(act.get("checkin_duration_s"))
            except (TypeError, ValueError):
                raise ConvertError("INVALID_DURATION", act_id)
        if checkin_s is not None and checkin_s < 0:
            raise ConvertError("INVALID_DURATION", act_id)
        end_s = start_s + (checkin_s or 0)
        if end_s > schedule.DAY:
            raise ConvertError("CROSS_DAY_OR_INVALID_WINDOW", act_id)
    elif end_day > day:
        # 单日时间线只表达当日部分；跨日段的完整占用由多日扫描补充。
        end_s = schedule.DAY
    elif end_day < day:
        raise ConvertError("NEGATIVE_INTERVAL", act_id)
    elif end_s < start_s:
        raise ConvertError("NEGATIVE_INTERVAL", act_id)
    kind = _activity_kind(act)
    if lodging:
        kind = "milestone"
    if end_s == start_s and kind not in {"milestone", "return"}:
        kind = "milestone"
    if legacy:
        buffer_s = 0
    elif act.get("buffer_s") is not None:
        try:
            buffer_s = int(act["buffer_s"])
        except (TypeError, ValueError):
            raise ConvertError("BUFFER_UNKNOWN", act_id)
    elif act.get("buffer_min") is not None:
        try:
            buffer_s = int(act["buffer_min"]) * 60
        except (TypeError, ValueError):
            raise ConvertError("BUFFER_UNKNOWN", act_id)
    elif kind in {"return", "train"} or act.get("reservation") or act.get("locked"):
        buffer_s = int(default_buffer_s)
    else:
        buffer_s = 0
    if buffer_s < 0:
        raise ConvertError("BUFFER_UNKNOWN", act_id)
    opens = 0
    closes = schedule.DAY
    for key, attr in (("opens", "opens"), ("open", "opens"), ("closes", "closes"), ("close", "closes")):
        value = act.get(key)
        if value in (None, ""):
            continue
        parsed = value if type(value) is int else _parse_clock(value)
        if parsed is None:
            raise ConvertError("WINDOW_CONFLICT", act_id)
        if attr == "opens":
            opens = int(parsed)
        else:
            closes = int(parsed)
    if not (0 <= opens < closes <= schedule.DAY):
        raise ConvertError("WINDOW_CONFLICT", act_id)
    mode = _normalize_mode(act.get("mode_in") or act.get("mode") or "walk")
    entry = _endpoint(act, "entry")
    exit_ep = _endpoint(act, "exit")
    stop = schedule.Stop(
        id=act_id,
        name=str(act.get("name") or act_id),
        start=start_s,
        end=end_s,
        entry=entry["point"],
        exit=exit_ep["point"],
        kind=kind,
        locked=bool(act.get("locked")),
        visited=str(act.get("status") or "") == "visited",
        reserved=bool(act.get("reservation")),
        buffer_s=buffer_s,
        mode_in=mode,
        opens=opens,
        closes=closes,
    )
    meta = {"entry": entry, "exit": exit_ep}
    return stop, meta


def _resolve_live_location(runtime, owner_id, endpoint: dict, plan_city: str, key: str, cache: dict) -> str:
    if endpoint.get("location"):
        return str(endpoint["location"])
    name = str(endpoint.get("name") or "").strip()
    if not name:
        return ""
    cache_key = ("poi", plan_city, name)
    if cache_key in cache:
        return str(cache[cache_key] or "")
    location = ""
    try:
        from app.tools.gateway import lookup

        result = lookup(
            runtime,
            owner_id,
            {"operation": "poi", "params": {"keywords": name, "region": plan_city}},
            f"{key}-poi-{uuid.uuid4().hex[:8]}",
        )
        status = str(result.get("status") or "")
        items = [item for item in (result.get("items") or []) if isinstance(item, dict) and _coords_text(item.get("location"))]
        if status == "ok" and items:
            target = _norm_name(name)
            chosen = next((item for item in items if _norm_name(str(item.get("name") or "")) == target), None)
            if chosen is None:
                chosen = next(
                    (item for item in items if target in _norm_name(str(item.get("name") or "")) or _norm_name(str(item.get("name") or "")) in target),
                    None,
                )
            if chosen is None and len(items) == 1:
                chosen = items[0]
            if chosen is not None:
                location = _coords_text(chosen.get("location"))
                if location and chosen.get("id"):
                    endpoint["route_ref"] = str(chosen["id"])
    except Exception:
        location = ""
    cache[cache_key] = location
    return location


def _norm_name(value) -> str:
    """地点名称比较：去掉空白与常见连接符并转小写。"""
    return re.sub(r"[\s·\-—()（）]+", "", str(value or "")).lower()


def _coord_pair(text: str) -> tuple[float, float] | None:
    """解析“lng,lat”坐标；无效时返回 None。"""
    parts = [part.strip() for part in str(text or "").split(",")]
    if len(parts) != 2:
        return None
    try:
        lng, lat = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if not (-180 <= lng <= 180 and -90 <= lat <= 90):
        return None
    return lng, lat


def _haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """两点球面直线距离（公里）。"""
    import math

    lng1, lat1 = math.radians(a[0]), math.radians(a[1])
    lng2, lat2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlng = lat2 - lat1, lng2 - lng1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


_ESTIMATE_SPEED_KMH = {"walk": 4.5, "drive": 25.0, "transit": 16.0, "bike": 12.0}
_ESTIMATE_DETOUR = {"walk": 1.25, "drive": 1.35, "transit": 1.3, "bike": 1.25}
_ESTIMATE_WAIT_S = {"walk": 0, "drive": 0, "transit": 480, "bike": 0}


def _estimate_leg(origin: str, destination: str, mode: str, now_dt: datetime, reason: str = "") -> dict | None:
    """高德路线不可用或缺少耗时时，用坐标距离和常规速度做兜底估算。"""
    a = _coord_pair(origin)
    b = _coord_pair(destination)
    speed = _ESTIMATE_SPEED_KMH.get(mode)
    if a is None or b is None or not speed:
        return None
    raw_km = _haversine_km(a, b)
    distance_km = raw_km * _ESTIMATE_DETOUR.get(mode, 1.25)
    distance_m = int(round(distance_km * 1000))
    duration_s = max(60, int(round(distance_km / speed * 3600)) + int(_ESTIMATE_WAIT_S.get(mode, 0)))
    valid_until = now_dt + timedelta(hours=1)
    return {
        "duration_s": duration_s,
        "distance_m": distance_m,
        "mode": mode,
        "mode_label": MODE_LABEL.get(mode, mode),
        "observed_at": now_dt.isoformat(),
        "valid_until": valid_until.isoformat(),
        "valid_until_dt": valid_until,
        "provider": "estimate",
        "source_ref": f"estimate:{mode}:haversine",
        "estimated": True,
        "estimate_basis": f"直线距离约 {raw_km:.2f} 公里，按 {speed:g} 公里/小时估算" + (f"（{reason}）" if reason else ""),
    }


_DEFAULT_ESTIMATE_MIN = {"walk": 15, "drive": 15, "transit": 20, "bike": 10}


def _default_estimate_leg(mode: str, now_dt: datetime, reason: str = "") -> dict | None:
    """缺少坐标时按城市内常规通行耗时兜底，避免因无法估算路程而拒绝增删景点。"""
    minutes = _DEFAULT_ESTIMATE_MIN.get(mode)
    if not minutes:
        return None
    duration_s = int(minutes) * 60
    valid_until = now_dt + timedelta(hours=1)
    return {
        "duration_s": duration_s,
        "distance_m": None,
        "mode": mode,
        "mode_label": MODE_LABEL.get(mode, mode),
        "observed_at": now_dt.isoformat(),
        "valid_until": valid_until.isoformat(),
        "valid_until_dt": valid_until,
        "provider": "estimate",
        "source_ref": f"estimate:{mode}:default",
        "estimated": True,
        "estimate_basis": f"缺少坐标，按城市内常规{MODE_LABEL.get(mode, mode)}约 {minutes} 分钟估算"
        + (f"（{reason}）" if reason else ""),
    }


def _lookup_route(runtime, owner_id, trip_id, from_ep: dict, to_ep: dict, bucket: int, plan_city: str, now_dt: datetime, key: str, poi_cache: dict, mode: str = "walk") -> tuple[dict | None, str]:
    normalized_mode = _normalize_mode(mode)
    operation = MODE_OPERATION.get(normalized_mode)
    if operation is None:
        return None, "MODE_UNSUPPORTED"
    profile = str(getattr(runtime, "profile", "fixture"))
    params = {
        "origin_ref": str(from_ep.get("route_ref") or ""),
        "destination_ref": str(to_ep.get("route_ref") or ""),
        "mode": operation,
        "query_bucket": f"plan:{bucket * 1800}",
    }
    if normalized_mode == "transit" and plan_city:
        params["city"] = plan_city
        params["cityd"] = plan_city
    if trip_id:
        params["trip_id"] = str(trip_id)
    origin = str(from_ep.get("location") or "")
    destination = str(to_ep.get("location") or "")
    if profile == "live":
        origin = _resolve_live_location(runtime, owner_id, from_ep, plan_city, key, poi_cache) or origin
        destination = _resolve_live_location(runtime, owner_id, to_ep, plan_city, key, poi_cache) or destination
        if not origin or not destination:
            return None, "MISSING_LOCATION"
        params["origin"] = origin
        params["destination"] = destination

    def _fallback(reason: str) -> tuple[dict | None, str]:
        # live 模式拿不到高德可信路线时，按坐标与常规速度兜底；缺少坐标时按城市内常规通行耗时兜底。
        if profile == "live":
            estimated = _estimate_leg(origin, destination, normalized_mode, now_dt, reason)
            if estimated is None:
                estimated = _default_estimate_leg(normalized_mode, now_dt, reason)
            if estimated is not None:
                return estimated, ""
        return None, reason

    try:
        from app.tools.gateway import lookup

        result = lookup(
            runtime,
            owner_id,
            {"operation": operation, "params": params},
            f"{key}-{operation}-{uuid.uuid4().hex[:10]}",
        )
    except Exception as exc:
        return _fallback(f"LOOKUP_ERROR_{type(exc).__name__.upper()}")
    status = str(result.get("status") or "")
    if status != "ok":
        return _fallback(f"ROUTE_{status.upper() or 'UNAVAILABLE'}")
    result_operation = str(result.get("operation") or operation)
    if result_operation != operation:
        return _fallback("MODE_MISMATCH")
    items = result.get("items") or []
    if len(items) != 1 or not isinstance(items[0], dict):
        return _fallback("ROUTE_EMPTY")
    item = items[0]
    item_mode = str(item.get("mode") or operation)
    if item_mode != operation:
        return _fallback("MODE_MISMATCH")
    duration = item.get("duration_s")
    if type(duration) is not int or duration <= 0:
        return _fallback("MISSING_DURATION")
    origin_ref = str(from_ep.get("route_ref") or "")
    destination_ref = str(to_ep.get("route_ref") or "")
    if item.get("origin_ref") is not None and str(item.get("origin_ref")) != origin_ref:
        return _fallback("DIRECTION_MISMATCH")
    if item.get("destination_ref") is not None and str(item.get("destination_ref")) != destination_ref:
        return _fallback("DIRECTION_MISMATCH")
    scope = result.get("query_scope") if isinstance(result.get("query_scope"), dict) else {}
    if str(scope.get("origin_ref") or origin_ref) != origin_ref or str(scope.get("destination_ref") or destination_ref) != destination_ref:
        return _fallback("DIRECTION_MISMATCH")
    scope_mode = str(scope.get("mode") or operation)
    if scope_mode != operation:
        return _fallback("MODE_MISMATCH")
    provider = str(result.get("provider") or "")
    expected = "amap" if profile == "live" else "fixture_map"
    if provider and provider != expected:
        return _fallback("PROVIDER_MISMATCH")
    if not str(result.get("source_ref") or "").strip():
        return _fallback("SOURCE_UNKNOWN")
    valid_dt = _parse_dt(result.get("valid_until"))
    if valid_dt is None:
        return _fallback("VALIDITY_UNKNOWN")
    if valid_dt <= now_dt:
        return _fallback("ROUTE_EXPIRED")
    observed_dt = _parse_dt(result.get("observed_at"))
    return {
        "duration_s": duration,
        "distance_m": item.get("distance_m"),
        "mode": normalized_mode,
        "mode_label": MODE_LABEL.get(normalized_mode, normalized_mode),
        "observed_at": observed_dt.isoformat() if observed_dt else str(result.get("observed_at") or ""),
        "valid_until": valid_dt.isoformat(),
        "valid_until_dt": valid_dt,
        "provider": provider or expected,
        "source_ref": str(result.get("source_ref") or ""),
        "estimated": False,
    }, ""


def _scan_day(rows: list[schedule.Stop], legs: schedule.Legs, now_ts: int) -> list[schedule.Issue]:
    try:
        return list(schedule._scan(tuple(rows), legs, now_ts))
    except ValueError as exc:
        code = str(exc) or "INVALID_ROW"
        return [schedule.Issue(code, tuple(row.id for row in rows))]


def _state(issues: list[schedule.Issue]) -> str:
    if not issues:
        return "timing_ok"
    if all(issue.code in {"ROUTE_UNKNOWN", "BUFFER_UNKNOWN"} for issue in issues):
        return "unverified"
    return "blocked"


def _issue_message(issue: schedule.Issue, rows_map: dict[str, schedule.Stop], edges: list[dict] | None = None, gap_map: dict[tuple[str, str], int] | None = None) -> str:
    code = issue.code
    ids = list(issue.ids)
    names = [rows_map.get(item).name if rows_map.get(item) else item for item in ids]
    if code == "WINDOW_CONFLICT" and ids:
        stop = rows_map.get(ids[0])
        if stop:
            return f"「{stop.name}」{_clock_text(stop.start)}-{_clock_text(stop.end)} 超出允许时段 {_clock_text(stop.opens)}-{_clock_text(stop.closes)}。"
        return "活动时间超出开放时段。"
    if code in {"ROUTE_UNKNOWN", "BUFFER_UNKNOWN", "TRAVEL_GAP_CONFLICT", "TIME_OVERLAP", "ORDER_CONFLICT", "RETURN_CONFLICT"} and len(ids) >= 2:
        a = rows_map.get(ids[0])
        b = rows_map.get(ids[1])
        if a and b:
            gap = gap_map.get((ids[0], ids[1])) if gap_map else None
            if gap is None:
                gap = b.start - a.end
            if code == "TIME_OVERLAP":
                return f"「{a.name}」到 {_clock_text(a.end)} 才结束，而「{b.name}」在 {_clock_text(b.start)} 已开始，时间重叠。"
            if code == "ORDER_CONFLICT":
                return f"「{b.name}」开始在 {_clock_text(b.start)}，早于前一站「{a.name}」的开始 {_clock_text(a.start)}，顺序冲突。"
            if code == "ROUTE_UNKNOWN":
                detail = ""
                for edge in edges or []:
                    if edge.get("from_id") == ids[0] and edge.get("to_id") == ids[1]:
                        detail = f"（{edge.get('reason') or '缺少可信路程证据'}）"
                        break
                label = MODE_LABEL.get(_normalize_mode(b.mode_in), "步行")
                return f"缺少「{a.name}」到「{b.name}」的可信{label}耗时{detail}，不能把未知路程当零。"
            if code == "BUFFER_UNKNOWN":
                return f"缺少到达「{b.name}」前的预留时间策略，不能判断是否赶得上。"
            travel_s = None
            label = MODE_LABEL.get(_normalize_mode(b.mode_in), "步行")
            for edge in edges or []:
                if edge.get("from_id") == ids[0] and edge.get("to_id") == ids[1]:
                    travel_s = edge.get("duration_s")
                    if edge.get("mode_label"):
                        label = str(edge["mode_label"])
                    break
            if travel_s is None:
                travel_s = issue.short_s if issue.short_s is not None else 0
            need = (travel_s or 0) + (b.buffer_s or 0)
            short = issue.short_s if issue.short_s is not None else max(0, need - gap)
            if code == "RETURN_CONFLICT":
                latest = ""
                if issue.latest_start is not None:
                    latest = f"；「{a.name}」最晚应在 {_clock_text(issue.latest_start)} 前结束"
                return (
                    f"「{a.name}」{_clock_text(a.end)} 结束到「{b.name}」{_clock_text(b.start)} 开始只剩 {_minutes_text(max(0, gap))}，"
                    f"需要{label} {_minutes_text(travel_s)} 加预留 {_minutes_text(b.buffer_s)}，缺 {_minutes_text(short)}{latest}。"
                )
            return (
                f"「{a.name}」{_clock_text(a.end)} 结束到「{b.name}」{_clock_text(b.start)} 开始只有 {_minutes_text(max(0, gap))}，"
                f"需要{label} {_minutes_text(travel_s)} 加预留 {_minutes_text(b.buffer_s)}，缺 {_minutes_text(short)}。"
            )
    return f"行程约束检查未通过（{code}）。"


def _input(message: str, code: str, fields: list[str] | None = None) -> dict:
    return {"code": code, "message": message, "fields": list(fields or [])}


def _first_diff_index(base_rows: list[schedule.Stop], candidate_rows: list[schedule.Stop]) -> int | None:
    for index in range(max(len(base_rows), len(candidate_rows))):
        if index >= len(base_rows) or index >= len(candidate_rows):
            return index
        a = base_rows[index]
        b = candidate_rows[index]
        if a.id != b.id or a.start != b.start or a.end != b.end:
            return index
    return None


def _reflow_day(rows: list[schedule.Stop], first: int | None, legs: schedule.Legs, now_ts: int, explicit_ids: set[str]) -> None:
    if first is None:
        return
    start_index = max(1, first)
    for index in range(start_index, len(rows)):
        a, b = rows[index - 1], rows[index]
        if b.fixed:
            return
        if b.id in explicit_ids:
            continue
        journey = schedule._travel(a, b, legs, now_ts)
        if journey is None or b.buffer_s is None:
            return
        earliest = a.end + journey + b.buffer_s
        if earliest <= b.start:
            return
        after = (earliest + 59) // 60 * 60
        rows[index] = replace(b, start=after, end=after + (b.end - b.start))
        if rows[index].end > schedule.DAY or after >= schedule.DAY:
            return


def _timeline_records(rows_by_day: dict[int, list[schedule.Stop]], acts_by_id: dict[str, dict]) -> list[dict]:
    """按绝对时间（第1天00:00起的秒数）排列跨日时间线，保留每个站在原日期的下标。"""
    records: list[dict] = []
    for day in sorted(rows_by_day):
        rows = rows_by_day.get(day) or []
        for index, stop in enumerate(rows):
            act = acts_by_id.get(stop.id)
            abs_start = (day - 1) * schedule.DAY + stop.start
            if act is not None and not _is_lodging(act):
                try:
                    end_day = int(act.get("end_day") or day)
                except (TypeError, ValueError):
                    end_day = day
                if end_day > day:
                    parsed_end = _parse_clock(act.get("end"))
                    local_end = parsed_end if parsed_end is not None else 0
                    abs_end = (end_day - 1) * schedule.DAY + local_end
                else:
                    abs_end = (day - 1) * schedule.DAY + stop.end
            else:
                abs_end = (day - 1) * schedule.DAY + stop.end
            records.append({
                "abs_start": abs_start,
                "abs_end": max(abs_start, abs_end),
                "day": day,
                "idx": index,
                "stop": stop,
            })
    records.sort(key=lambda item: (item["abs_start"], item["day"], item["idx"]))
    return records


def _within_day_adjacent(a: dict, b: dict) -> bool:
    return a["day"] == b["day"] and b["idx"] == a["idx"] + 1


def _travel_multi(a_stop: schedule.Stop, a_abs_end: int, b_stop: schedule.Stop, legs: schedule.Legs, now: int) -> int | None:
    local_end = a_abs_end % schedule.DAY
    return schedule._travel(replace(a_stop, end=local_end), b_stop, legs, now)


def _scan_cross_day(records: list[dict], legs: schedule.Legs, now: int) -> list[tuple[int, schedule.Issue, int]]:
    """补充检查跨日相邻站（含跨午夜活动与次日首站、前一日末站与次日首站）。"""
    found: list[tuple[int, schedule.Issue, int]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for ra, rb in zip(records, records[1:]):
        if _within_day_adjacent(ra, rb):
            continue
        a, b = ra["stop"], rb["stop"]
        pair = (a.id, b.id)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        travel = _travel_multi(a, ra["abs_end"], b, legs, now)
        gap = rb["abs_start"] - ra["abs_end"]
        day = rb["day"]
        issues: list[schedule.Issue] = []
        if travel is None:
            issues.append(schedule.Issue("ROUTE_UNKNOWN", pair))
        if b.buffer_s is None:
            issues.append(schedule.Issue("BUFFER_UNKNOWN", pair))
        known = travel is not None and b.buffer_s is not None
        need = (travel + b.buffer_s) if known else None
        short = max(0, need - gap) if known else None
        if gap < 0:
            issues.append(schedule.Issue("TIME_OVERLAP", pair, short))
        if known and short:
            if b.kind == "return":
                bound = rb["abs_start"] - need - (ra["abs_end"] - ra["abs_start"])
                latest = (bound % schedule.DAY) // 60 * 60 if bound >= 0 else None
                issues.append(schedule.Issue("RETURN_CONFLICT", pair, short, latest))
            elif gap >= 0:
                issues.append(schedule.Issue("TRAVEL_GAP_CONFLICT", pair, short))
        for issue in issues:
            found.append((day, issue, gap))
    return found


def _reflow_multi_day(
    rows_by_day: dict[int, list[schedule.Stop]],
    first_diff_by_day: dict[int, int | None],
    legs: schedule.Legs,
    now_ts: int,
    explicit_ids: set[str],
    acts_by_id: dict[str, dict],
    max_day: int,
) -> set[str]:
    """跨日向前顺延：越过午夜的站迁移到次日并继续检查后续连接。"""
    moved_ids: set[str] = set()
    for day in sorted(first_diff_by_day):
        first = first_diff_by_day.get(day)
        if first is None:
            continue
        rows = rows_by_day.get(day) or []
        if not rows:
            continue
        anchor_index = min(max(0, int(first)), len(rows) - 1)
        anchor_id = rows[anchor_index].id
        records = _timeline_records(rows_by_day, acts_by_id)
        id_index = {item["stop"].id: index for index, item in enumerate(records)}
        anchor_global = id_index.get(anchor_id)
        if anchor_global is None:
            continue
        cur_index = anchor_global + 1 if int(first) == 0 else anchor_global
        if cur_index <= 0 or cur_index >= len(records):
            continue
        prev = records[cur_index - 1]
        while 0 < cur_index < len(records):
            cur = records[cur_index]
            stop = cur["stop"]
            if stop.fixed:
                break
            if stop.id in explicit_ids:
                prev = cur
                cur_index += 1
                continue
            journey = _travel_multi(prev["stop"], prev["abs_end"], stop, legs, now_ts)
            if journey is None or stop.buffer_s is None:
                break
            earliest = prev["abs_end"] + journey + stop.buffer_s
            if earliest <= cur["abs_start"]:
                break
            after = (earliest + 59) // 60 * 60
            duration = cur["abs_end"] - cur["abs_start"]
            new_end_abs = after + duration
            new_day = after // schedule.DAY + 1
            new_start_local = after % schedule.DAY
            new_end_day = new_end_abs // schedule.DAY + 1
            new_end_local = new_end_abs % schedule.DAY
            if new_day > max_day or new_end_day > max_day:
                break
            old_day = cur["day"]
            clipped_end = new_end_local if new_end_day == new_day else schedule.DAY
            new_stop = replace(stop, start=new_start_local, end=clipped_end)
            act = acts_by_id.get(stop.id)
            if old_day == new_day:
                day_rows = rows_by_day.get(old_day) or []
                for position, row in enumerate(day_rows):
                    if row.id == stop.id:
                        day_rows[position] = new_stop
                        break
                rows_by_day[old_day] = day_rows
                if act is not None:
                    _set_activity_span(act, new_day, new_start_local, new_end_day, new_end_local)
                moved_ids.add(stop.id)
                updated = {**cur, "stop": new_stop, "abs_start": after, "abs_end": new_end_abs}
                records[cur_index] = updated
                prev = updated
                cur_index += 1
                continue
            # 跨过午夜：从原日期移除，按新开始时间插入次日。
            rows_by_day[old_day] = [row for row in (rows_by_day.get(old_day) or []) if row.id != stop.id]
            target_rows = rows_by_day.setdefault(new_day, [])
            target_rows.append(new_stop)
            target_rows.sort(key=lambda row: (row.start, row.id))
            rows_by_day[new_day] = target_rows
            if act is not None:
                _set_activity_span(act, new_day, new_start_local, new_end_day, new_end_local)
            moved_ids.add(stop.id)
            records = _timeline_records(rows_by_day, acts_by_id)
            id_index = {item["stop"].id: index for index, item in enumerate(records)}
            moved_at = id_index.get(stop.id)
            if moved_at is None or moved_at + 1 >= len(records):
                break
            prev = records[moved_at]
            cur_index = moved_at + 1
    return moved_ids


def _lodging_stays(plan: dict) -> list[dict]:
    """列出住宿期，便于与入住动作、交通占用区分展示。"""
    dates = [str(item) for item in (plan.get("dates") or [])]
    stays: list[dict] = []
    for act in plan.get("activities") or []:
        if not isinstance(act, dict) or not _is_lodging(act):
            continue
        if str(act.get("status") or "") == "cancelled":
            continue
        day = int(act.get("day") or 1)
        end_day = int(act.get("end_day") or day)
        check_in = str(act.get("check_in") or act.get("checkIn") or "").strip()
        check_out = str(act.get("check_out") or act.get("checkOut") or "").strip()
        check_in_day, check_out_day = day, end_day
        if check_in and check_in in dates:
            check_in_day = dates.index(check_in) + 1
        if check_out and check_out in dates:
            check_out_day = dates.index(check_out) + 1
        if end_day > day:
            check_out_day = max(check_out_day, end_day)
        check_in_time = str(act.get("start") or act.get("checkin_time") or "")
        if end_day > day and str(act.get("end") or ""):
            check_out_time = str(act.get("end"))
        else:
            check_out_time = str(act.get("checkout_time") or "12:00")
        if check_out_day <= check_in_day and check_out_time <= check_in_time:
            continue
        nights = max(1, check_out_day - check_in_day)
        start_s = _parse_clock(check_in_time)
        action_duration = 0
        if end_day > day:
            if act.get("checkin_duration_min") is not None or act.get("checkin_min") is not None:
                try:
                    action_duration = int(act.get("checkin_duration_min", act.get("checkin_min"))) * 60
                except (TypeError, ValueError):
                    action_duration = 0
            elif act.get("checkin_duration_s") is not None:
                try:
                    action_duration = int(act.get("checkin_duration_s"))
                except (TypeError, ValueError):
                    action_duration = 0
        elif start_s is not None:
            end_s = _parse_clock(act.get("end") or act.get("start"))
            action_duration = max(0, (end_s or start_s) - start_s)
        stays.append({
            "activity_id": str(act.get("id") or ""),
            "name": str(act.get("name") or ""),
            "check_in_day": check_in_day,
            "check_in": check_in_time,
            "check_out_day": check_out_day,
            "check_out": check_out_time,
            "nights": nights,
            "checkin_action": {
                "day": day,
                "start": check_in_time,
                "end": _clock_text((start_s or 0) + action_duration),
            },
        })
    return stays


def _act_day(act: dict) -> int:
    """活动所属行程日；保留 0/负数（行程前交通、住宿锚点），避免被或运算改成第 1 天。"""
    raw = act.get("day")
    if raw in (None, ""):
        return 1
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 1


def _is_outside_day_anchor(act: dict) -> bool:
    """带绝对日期的固定交通/住宿允许落在行程日期之外（行程前/行程后锚点）。"""
    if not isinstance(act, dict):
        return False
    kind = _activity_kind(act)
    if kind != "train" and not _is_lodging(act):
        return False
    return bool(str(act.get("date") or act.get("depart_date") or act.get("check_in") or "").strip())


def _activity_time_snapshot(act: dict) -> tuple[int, str, str, int]:
    day = _act_day(act)
    end_day = int(act.get("end_day") if act.get("end_day") not in (None, "") else day)
    return (day, str(act.get("start") or ""), str(act.get("end") or act.get("start") or ""), end_day)


def _snapshot_payload(act: dict | None) -> dict | None:
    if not act:
        return None
    day, start, end, end_day = _activity_time_snapshot(act)
    payload = {"day": day, "start": start, "end": end}
    if end_day != day:
        payload["end_day"] = end_day
    date_text = str(act.get("date") or act.get("depart_date") or act.get("check_in") or "").strip()[:10]
    if date_text:
        payload["date"] = date_text
    return payload


def _set_activity_span(act: dict, day: int, start_s: int, end_day: int, end_s: int) -> None:
    """写入跨日可表达的起止日期与时刻；结束落在次日 00:00 用次日 + 00:00 表示。"""
    day = int(day)
    start_s = int(start_s) % schedule.DAY
    if _is_lodging(act) and _activity_crosses_day(act, day):
        # 跨夜住宿：只把入住动作的起始日/时刻写回，退房日期与时间保持原样。
        act["day"] = day
        act["start"] = _clock_text(start_s)
        act["checkin_time"] = act["start"]
        return
    end_day = int(end_day)
    end_clock = _clock_text(int(end_s) % schedule.DAY) if int(end_s) != schedule.DAY else "00:00"
    act["day"] = day
    act["start"] = _clock_text(start_s)
    act["end"] = end_clock
    if _is_lodging(act):
        act["checkin_time"] = act["start"]
    if end_day != day:
        act["end_day"] = end_day
    elif act.get("end_day") is not None:
        act["end_day"] = day


def _set_activity_time(act: dict, start_s: int, end_s: int) -> None:
    if _is_lodging(act) and _activity_crosses_day(act):
        # 只改入住动作的开始时刻，保留原退房日期/时间。
        act["start"] = _clock_text(int(start_s) % schedule.DAY)
        act["checkin_time"] = act["start"]
        return
    day = int(act.get("day") or 1)
    start_s = max(0, min(schedule.DAY - 60, int(start_s)))
    end_day = day + int(end_s) // schedule.DAY if int(end_s) >= schedule.DAY else day
    local_end = int(end_s) % schedule.DAY if int(end_s) >= schedule.DAY else int(end_s)
    if end_day == day and local_end >= schedule.DAY - 60 and int(end_s) >= schedule.DAY:
        local_end = schedule.DAY - 60
    _set_activity_span(act, day, start_s, end_day, local_end)


def apply_goal_to_plan(runtime, owner_id, trip_id, plan: dict, goal: dict, *, policy: str | None = None, day_filter: int | None = None, leg_cache: dict | None = None, collect_options: bool = True, now: datetime | None = None, evidence_key: str = "") -> dict:
    """只读模拟一次行程变更，返回候选计划、冲突、差异和可选方案。"""
    goal = copy.deepcopy(dict(goal or {}))
    adopt_option = goal.pop("adopt_option", None)
    if isinstance(adopt_option, dict) and adopt_option:
        option_kind = str(adopt_option.get("kind") or "").strip().lower()
        if option_kind == "reflow":
            goal["policy"] = "reflow"
        elif option_kind == "shorter_duration":
            target = str(adopt_option.get("activity_id") or "").strip()
            duration = adopt_option.get("duration_min", adopt_option.get("duration_minutes"))
            if target and duration is not None:
                existing = goal.get("resizes") if isinstance(goal.get("resizes"), list) else []
                goal["resizes"] = [*existing, {"activity_id": target, "duration_min": duration}]
            else:
                goal["_adopt_error"] = "shorter_duration 方案缺少 activity_id 或 duration_min。"
        elif option_kind == "earlier_start":
            target = str(adopt_option.get("activity_id") or "").strip()
            start = adopt_option.get("start")
            if target and start:
                existing = goal.get("reschedules") if isinstance(goal.get("reschedules"), list) else []
                goal["reschedules"] = [*existing, {"activity_id": target, "start": start}]
            else:
                goal["_adopt_error"] = "earlier_start 方案缺少 activity_id 或 start。"
        else:
            goal["_adopt_error"] = f"不支持的备选方案类型：{option_kind or '未知'}。"
    now_dt = now or _now(runtime)
    now_ts = int(now_dt.timestamp())
    policy_value = str(policy or goal.get("policy") or "strict").strip().lower()
    base_plan = copy.deepcopy(plan or {})
    activities_orig = [copy.deepcopy(item) for item in (base_plan.get("activities") or []) if isinstance(item, dict)]
    base_snapshot = {str(item.get("id")): copy.deepcopy(item) for item in activities_orig if item.get("status") != "cancelled"}
    plan_city = str(base_plan.get("city") or "").strip()
    default_buffer_s = DEFAULT_ANCHOR_BUFFER_S
    if goal.get("buffer_s") is not None:
        try:
            default_buffer_s = int(goal["buffer_s"])
        except (TypeError, ValueError):
            default_buffer_s = DEFAULT_ANCHOR_BUFFER_S

    input_errors: list[dict] = []
    fixed_issues: list[dict] = []
    if goal.get("_adopt_error"):
        input_errors.append(_input(str(goal.pop("_adopt_error")), "BAD_OPTION", ["adopt_option"]))

    if policy_value not in {"strict", "reflow"}:
        input_errors.append(_input("只支持 strict 或 reflow 策略。", "BAD_POLICY", ["policy"]))

    max_day = max(
        1,
        len(base_plan.get("dates") or []),
        int(base_plan.get("days") or 1),
        max([int(item.get("day") or 1) for item in activities_orig if int(item.get("day") or 1) > 0] or [1]),
    )
    day_lists: dict[int, list[dict]] = {day: [] for day in range(1, max_day + 1)}
    seen_ids: set[str] = set()
    for item in activities_orig:
        if str(item.get("status") or "") == "cancelled":
            continue
        act_id = str(item.get("id") or "")
        if not act_id:
            input_errors.append(_input("行程中存在缺少编号的活动，无法检查。", "BAD_STOP", ["activities"]))
            continue
        if act_id in seen_ids:
            input_errors.append(_input(f"行程中存在重复活动编号 {act_id}。", "DUPLICATE_ID", ["activities"]))
            continue
        seen_ids.add(act_id)
        day = _act_day(item)
        if day < 1 and not _is_outside_day_anchor(item):
            input_errors.append(_input(f"「{item.get('name') or act_id}」的日期无效。", "INVALID_DAY", ["day"]))
            continue
        if day > len(day_lists):
            while day > len(day_lists):
                day_lists.setdefault(len(day_lists) + 1, [])
        day_lists.setdefault(day, []).append(item)
    for day in day_lists:
        day_lists[day].sort(key=lambda item: (_parse_clock(item.get("start")) if _parse_clock(item.get("start")) is not None else 0))

    # 收集变更动作。支持传统单动作字段，也支持 actions/changes 数组一次提交多个动作。
    changes: list[dict] = []

    def _text(value) -> str:
        return "" if value is None else str(value).strip()

    def _append_spec(kind_value, bucket: str, bucket_index: int | None, data: dict) -> None:
        kind = _text(kind_value).lower()
        if kind not in {"add", "remove", "reschedule", "resize", "shift_after"}:
            input_errors.append(_input(f"不支持的行程变更动作：{kind_value}。", "BAD_ACTION", ["action"]))
            return
        if kind == "add":
            if isinstance(data.get("activity"), dict):
                raw = copy.deepcopy(data["activity"])
                target = _text(
                    data.get("after_activity_id")
                    or data.get("insert_after")
                    or data.get("target")
                    or raw.get("after_activity_id")
                    or raw.get("insert_after")
                )
            else:
                names = data.get("activity_names") if isinstance(data.get("activity_names"), list) else []
                name = _text(data.get("activity_name") or data.get("name") or (names[0] if names else "") or data.get("target"))
                raw = {
                    "id": data.get("id") or data.get("activity_id"),
                    "name": name or "新增活动",
                    "place": data.get("place") or name,
                    "day": data.get("day"),
                    "start": data.get("start"),
                    "end": data.get("end"),
                    "kind": data.get("kind") or "visit",
                    "status": data.get("status") or "planned",
                    "locked": bool(data.get("locked")),
                    "reservation": bool(data.get("reservation")),
                }
                if data.get("ref"):
                    raw["ref"] = data.get("ref")
                duration_min = data.get("duration_min", data.get("duration_minutes"))
                if duration_min is not None:
                    raw["duration_min"] = duration_min
                if data.get("duration_s") is not None:
                    raw["duration_s"] = data.get("duration_s")
                if data.get("mode_in") or data.get("mode"):
                    raw["mode_in"] = data.get("mode_in") or data.get("mode")
                target = _text(data.get("after_activity_id") or data.get("insert_after") or data.get("target"))
                raw = {key: value for key, value in raw.items() if value is not None}
            changes.append({
                "kind": "add",
                "target": target,
                "activity": raw,
                "bucket": bucket,
                "bucket_index": bucket_index,
            })
            return
        if kind == "remove":
            names = data.get("activity_names") if isinstance(data.get("activity_names"), list) else []
            target = _text(data.get("activity_id") or data.get("target") or data.get("id") or (names[0] if names else ""))
            changes.append({"kind": "remove", "target": target, "bucket": bucket, "bucket_index": bucket_index})
            return
        if kind == "reschedule":
            changes.append({
                "kind": "reschedule",
                "target": _text(data.get("activity_id") or data.get("target") or data.get("id")),
                "start": data.get("start"),
                "day": data.get("day", data.get("target_day")),
                "bucket": bucket,
                "bucket_index": bucket_index,
            })
            return
        if kind == "resize":
            changes.append({
                "kind": "resize",
                "target": _text(data.get("activity_id") or data.get("target") or data.get("id")),
                "duration_min": data.get("duration_min", data.get("duration_minutes")),
                "duration_s": data.get("duration_s"),
                "end": data.get("end"),
                "bucket": bucket,
                "bucket_index": bucket_index,
            })
            return
        changes.append({
            "kind": "shift_after",
            "target": _text(data.get("activity_id") or data.get("target") or data.get("id")),
            "delta_min": data.get("delta_min", data.get("delta_minutes")),
            "delta_s": data.get("delta_s"),
            "bucket": bucket,
            "bucket_index": bucket_index,
        })

    ordered = goal.get("actions") if isinstance(goal.get("actions"), list) else goal.get("changes") if isinstance(goal.get("changes"), list) else []
    if ordered:
        for idx, spec in enumerate(ordered):
            if not isinstance(spec, dict):
                input_errors.append(_input("批量变更动作格式不正确。", "INVALID_INPUT", ["actions"]))
                continue
            _append_spec(spec.get("action") or spec.get("kind") or spec.get("type"), "actions", idx, spec)
    if isinstance(goal.get("remove_activity_ids"), list):
        for idx, value in enumerate(goal.get("remove_activity_ids") or []):
            _append_spec("remove", "remove_activity_ids", idx, {"activity_id": value})
    if isinstance(goal.get("add_activities"), list):
        insert_default = str(goal.get("insert_after") or goal.get("after_activity_id") or "")
        for idx, item in enumerate(goal.get("add_activities") or []):
            if not isinstance(item, dict):
                input_errors.append(_input("新增活动格式不正确。", "INVALID_INPUT", ["activities"]))
                continue
            target = str(item.get("after_activity_id") or item.get("insert_after") or insert_default or "")
            _append_spec("add", "add_activities", idx, {"activity": item, "after_activity_id": target})
    if isinstance(goal.get("reschedule"), dict) and goal.get("reschedule"):
        _append_spec("reschedule", "reschedule", None, goal["reschedule"])
    if isinstance(goal.get("reschedules"), list):
        for idx, item in enumerate(goal.get("reschedules") or []):
            if isinstance(item, dict) and item:
                _append_spec("reschedule", "reschedules", idx, item)
    if isinstance(goal.get("resize"), dict) and goal.get("resize"):
        _append_spec("resize", "resize", None, goal["resize"])
    if isinstance(goal.get("resizes"), list):
        for idx, item in enumerate(goal.get("resizes") or []):
            if isinstance(item, dict) and item:
                _append_spec("resize", "resizes", idx, item)
    if isinstance(goal.get("shift_after"), dict) and goal.get("shift_after"):
        _append_spec("shift_after", "shift_after", None, goal["shift_after"])
    if isinstance(goal.get("shift_afters"), list):
        for idx, item in enumerate(goal.get("shift_afters") or []):
            if isinstance(item, dict) and item:
                _append_spec("shift_after", "shift_afters", idx, item)
    if policy_value == "reflow" and any(change["kind"] == "shift_after" for change in changes):
        input_errors.append(_input("shift_after 是明确的整段平移，不能与 reflow 同时使用。", "INCOMPATIBLE_POLICY", ["policy"]))

    # 应用变更到候选活动列表。
    direct_reason: dict[str, str] = {}
    explicit_ids: set[str] = set()
    added_snapshots: dict[str, dict] = {}
    removed_ids: list[str] = []

    def find_activity(act_id: str):
        for day, items in working_lists.items():
            for index, item in enumerate(items):
                if str(item.get("id") or "") == act_id:
                    return day, index, item
        return None

    def fixed_problem(act: dict, op_label: str) -> None:
        reason = _fixed_reason(act) or "fixed"
        label = {
            "visited": "已到访",
            "return_anchor": "返程固定点",
            "transport": "固定交通",
            "locked": "已锁定",
            "reservation": "已预约",
            "fixed": "固定项",
        }.get(reason, reason)
        fixed_issues.append({
            "code": "FIXED_ACTIVITY",
            "day": int(act.get("day") or 1),
            "activity_ids": [str(act.get("id") or "")],
            "names": [str(act.get("name") or act.get("id") or "")],
            "blocking": True,
            "fixed_reason": reason,
            "message": f"「{act.get('name') or act.get('id')}」是{label}，不能{op_label}。",
        })

    working_lists = copy.deepcopy(day_lists)
    last_inserted_after: dict[str, str] = {}
    # 允许在变化过程中新增天数，但不超过行程天数。
    for change in changes:
        if input_errors or fixed_issues:
            break
        kind = change["kind"]
        target = str(change.get("target") or "")
        if kind == "remove":
            if not target:
                input_errors.append(_input("请说明要取消哪个活动。", "MISSING_TARGET", ["activity_id"]))
                continue
            found = find_activity(target)
            if found is None:
                input_errors.append(_input(f"行程里没有找到活动 {target}。", "TARGET_NOT_FOUND", ["activity_id"]))
                continue
            day, index, item = found
            if _is_fixed(item):
                fixed_problem(item, "取消")
                continue
            working_lists[day].pop(index)
            direct_reason[target] = "remove"
            removed_ids.append(target)
            continue
        if kind == "add":
            raw = copy.deepcopy(change.get("activity") or {})
            day_value = raw.get("day")
            if day_value in (None, ""):
                input_errors.append(_input("请说明新增活动安排在第几天。", "MISSING_DAY", ["day"]))
                continue
            try:
                day = int(day_value)
            except (TypeError, ValueError):
                input_errors.append(_input("新增活动的天数格式不正确。", "INVALID_DAY", ["day"]))
                continue
            raw_kind_preview = _activity_kind(raw)
            outside_day_ok = (day < 1 or day > max_day) and (
                raw_kind_preview == "train" and bool(str(raw.get("date") or raw.get("depart_date") or "").strip())
                or _is_lodging(raw) and bool(str(raw.get("date") or raw.get("check_in") or "").strip())
            )
            if (day < 1 or day > max_day) and not outside_day_ok:
                input_errors.append(_input(f"新增活动日期超出这趟行程范围（1-{max_day} 天）。", "INVALID_DAY", ["day"]))
                continue
            start_text = str(raw.get("start") or "").strip()
            if not start_text:
                input_errors.append(_input("请说明新增活动的开始时间。", "MISSING_START", ["start"]))
                continue
            start_s = _parse_clock(start_text)
            if start_s is None:
                input_errors.append(_input("新增活动的开始时间应为 HH:MM。", "INVALID_CLOCK", ["start"]))
                continue
            end_s = None
            duration_s = None
            if raw.get("duration_min", raw.get("duration_minutes")) is not None:
                try:
                    duration_s = int(raw.get("duration_min", raw.get("duration_minutes"))) * 60
                except (TypeError, ValueError):
                    duration_s = 0
            elif raw.get("duration_s") is not None:
                try:
                    duration_s = int(raw.get("duration_s"))
                except (TypeError, ValueError):
                    duration_s = 0
            raw_kind = _activity_kind(raw)
            end_day = int(raw.get("end_day") or day)
            if duration_s is not None:
                if duration_s < 0 or (duration_s == 0 and raw_kind not in {"milestone", "return"}):
                    input_errors.append(_input("新增活动的时长必须大于 0。", "NEEDS_DURATION", ["duration_min"]))
                    continue
                end_s = start_s + duration_s
            elif str(raw.get("end") or "").strip():
                parsed_end = _parse_clock(raw.get("end"))
                if parsed_end is None:
                    input_errors.append(_input("新增活动的结束时间应为 HH:MM。", "INVALID_CLOCK", ["end"]))
                    continue
                if end_day != day:
                    if raw_kind != "train" or end_day != day + 1:
                        input_errors.append(_input("暂不支持新增跨日活动的自动检查，请拆成当天时段或先确认跨日安排。", "CROSS_DAY_UNSUPPORTED", ["end_day"]))
                        continue
                    parsed_end = schedule.DAY
                elif parsed_end < start_s or (parsed_end == start_s and raw_kind not in {"milestone", "return"}):
                    input_errors.append(_input("新增活动的结束时间必须晚于开始时间，请给出明确时长。", "NEEDS_DURATION", ["end", "duration_min"]))
                    continue
                end_s = parsed_end
            else:
                input_errors.append(_input("新增活动缺少时长，请说明要停留多久。", "MISSING_DURATION", ["duration_min", "end"]))
                continue
            if end_s > schedule.DAY or (end_s >= schedule.DAY and end_day == day):
                input_errors.append(_input("新增活动跨到第二天，当前单日检查不支持，请调整时间。", "CROSS_DAY_UNSUPPORTED", ["end"]))
                continue
            act_id = str(raw.get("id") or f"add-{uuid.uuid4().hex[:8]}")
            if act_id in seen_ids or any(str(item.get("id") or "") == act_id for items in working_lists.values() for item in items):
                input_errors.append(_input(f"活动编号 {act_id} 已存在。", "ACTIVITY_EXISTS", ["activity_id"]))
                continue
            raw["id"] = act_id
            raw["day"] = day
            raw["start"] = _clock_text(start_s)
            if end_day != day:
                raw["end"] = _clock_text(parsed_end) if parsed_end < schedule.DAY else str(raw.get("end") or _clock_text(start_s))
                raw["end_day"] = end_day
            else:
                raw["end"] = _clock_text(end_s)
                raw["end_day"] = day
            raw.setdefault("name", act_id)
            raw.setdefault("place", str(raw.get("name") or act_id))
            raw.setdefault("status", "planned")
            raw.setdefault("locked", False)
            raw.setdefault("reservation", False)
            target_found = False
            if target:
                lookup_target = last_inserted_after.get(target, target)
                found = find_activity(lookup_target)
                if found is None:
                    input_errors.append(_input(f"没找到要插在其后的活动 {target}。", "TARGET_NOT_FOUND", ["after_activity_id"]))
                    continue
                target_day, target_index, _target_act = found
                if target_day != day:
                    input_errors.append(_input(f"新增活动应与「{_target_act.get('name') or target}」安排在同一天，或不要指定相邻站。", "TARGET_DAY_MISMATCH", ["day", "after_activity_id"]))
                    continue
                working_lists[day].insert(target_index + 1, raw)
                last_inserted_after[target] = act_id
                target_found = True
            if not target_found:
                items = working_lists.setdefault(day, [])
                insert_at = len(items)
                for index, item in enumerate(items):
                    existing_start = _parse_clock(item.get("start"))
                    if existing_start is not None and existing_start > start_s:
                        insert_at = index
                        break
                items.insert(insert_at, raw)
            seen_ids.add(act_id)
            direct_reason[act_id] = "add"
            explicit_ids.add(act_id)
            added_snapshots[act_id] = copy.deepcopy(raw)
            continue

        if kind in {"reschedule", "resize", "shift_after"} and not target:
            input_errors.append(_input("请说明要修改哪个活动。", "MISSING_TARGET", ["activity_id"]))
            continue
        found = find_activity(target) if target else None
        if found is None:
            input_errors.append(_input(f"行程里没有找到活动 {target}。", "TARGET_NOT_FOUND", ["activity_id"]))
            continue
        day, index, item = found
        if _is_fixed(item):
            fixed_problem(item, {"reschedule": "改期", "resize": "调整时长", "shift_after": "整体顺延"}[kind])
            continue
        old_start = _parse_clock(item.get("start"))
        old_end = _parse_clock(item.get("end") or item.get("start"))
        if old_start is None or old_end is None:
            input_errors.append(_input(f"「{item.get('name') or target}」原时间格式不正确。", "INVALID_CLOCK", ["start", "end"]))
            continue
        old_end_day = int(item.get("end_day") or day)
        if old_end_day < day:
            input_errors.append(_input(f"「{item.get('name') or target}」原时间格式不正确。", "INVALID_CLOCK", ["start", "end"]))
            continue
        old_duration = (old_end_day - day) * schedule.DAY + old_end - old_start
        if old_duration < 0:
            input_errors.append(_input(f"「{item.get('name') or target}」原时间格式不正确。", "INVALID_CLOCK", ["start", "end"]))
            continue
        if kind == "reschedule":
            start_text = str(change.get("start") or "").strip()
            if not start_text:
                input_errors.append(_input("请说明要改到几点。", "MISSING_START", ["start"]))
                continue
            start_s = _parse_clock(start_text)
            if start_s is None:
                input_errors.append(_input("改期时间应为 HH:MM。", "INVALID_CLOCK", ["start"]))
                continue
            target_day_raw = change.get("day")
            target_day = day
            if target_day_raw not in (None, ""):
                try:
                    target_day = int(target_day_raw)
                except (TypeError, ValueError):
                    input_errors.append(_input("改到第几天应为正整数。", "INVALID_DAY", ["day"]))
                    continue
                if target_day < 1 or target_day > max_day:
                    input_errors.append(_input(f"改期日期超出这趟行程范围（1-{max_day} 天）。", "INVALID_DAY", ["day"]))
                    continue
            if _is_lodging(item) and _activity_crosses_day(item, day):
                # 跨夜住宿只允许调整入住时刻，退房日期与住宿期保持不动。
                if target_day != day:
                    input_errors.append(_input("跨夜住宿暂不支持把入住动作直接改到另一天。", "CROSS_DAY_UNSUPPORTED", ["day"]))
                    continue
                _set_activity_span(item, day, start_s, old_end_day, old_end)
                direct_reason[target] = "reschedule"
                explicit_ids.add(target)
                continue
            end_total = start_s + old_duration
            end_day = target_day + end_total // schedule.DAY
            end_s = end_total % schedule.DAY
            if end_day > max_day:
                input_errors.append(_input("改期后的结束日期超出这趟行程范围。", "CROSS_DAY_UNSUPPORTED", ["start", "day"]))
                continue
            if target_day != day:
                working_lists[day].pop(index)
                working_lists.setdefault(target_day, []).append(item)
                working_lists[target_day].sort(key=lambda row: _parse_clock(row.get("start")) if _parse_clock(row.get("start")) is not None else 0)
            _set_activity_span(item, target_day, start_s, end_day, end_s)
            direct_reason[target] = "reschedule"
            explicit_ids.add(target)
            continue
        if kind == "resize":
            duration_s = None
            if change.get("duration_min", change.get("duration_minutes")) is not None:
                try:
                    duration_s = int(change.get("duration_min", change.get("duration_minutes"))) * 60
                except (TypeError, ValueError):
                    duration_s = 0
            elif change.get("duration_s") is not None:
                try:
                    duration_s = int(change.get("duration_s"))
                except (TypeError, ValueError):
                    duration_s = 0
            elif str(change.get("end") or "").strip():
                parsed_end = _parse_clock(change.get("end"))
                if parsed_end is None:
                    input_errors.append(_input("结束时间应为 HH:MM。", "INVALID_CLOCK", ["end"]))
                    continue
                duration_s = parsed_end - old_start
            if duration_s is None:
                input_errors.append(_input("请说明要把活动时长调整为多少分钟。", "MISSING_DURATION", ["duration_min"]))
                continue
            if duration_s <= 0 or _activity_kind(item) == "milestone":
                input_errors.append(_input("调整后的活动时长必须大于 0。", "INVALID_DURATION", ["duration_min"]))
                continue
            if old_end_day != day:
                input_errors.append(_input("跨日活动的时长暂不支持直接调整，请改为改期或拆成单日时段。", "CROSS_DAY_UNSUPPORTED", ["duration_min"]))
                continue
            end_total = old_start + duration_s
            end_day = day + end_total // schedule.DAY
            end_s = end_total % schedule.DAY
            if end_day > max_day or end_day > day + 1:
                input_errors.append(_input("调整时长后超出本次行程范围，请缩短时长或提前开始。", "CROSS_DAY_UNSUPPORTED", ["duration_min"]))
                continue
            _set_activity_span(item, day, old_start, end_day, end_s)
            direct_reason[target] = "resize"
            explicit_ids.add(target)
            continue
        if kind == "shift_after":
            delta_s = None
            if change.get("delta_min", change.get("delta_minutes")) is not None:
                try:
                    delta_s = int(change.get("delta_min", change.get("delta_minutes"))) * 60
                except (TypeError, ValueError):
                    delta_s = 0
            elif change.get("delta_s") is not None:
                try:
                    delta_s = int(change.get("delta_s"))
                except (TypeError, ValueError):
                    delta_s = 0
            if delta_s is None:
                input_errors.append(_input("请说明要顺延或提前多少分钟。", "MISSING_DELTA", ["delta_min"]))
                continue
            if delta_s == 0:
                input_errors.append(_input("平移分钟数不能为 0。", "INVALID_SHIFT", ["delta_min"]))
                continue
            items = working_lists.get(day) or []
            chain: list[tuple[dict, int, int, int, int]] = []
            before_error_count = len(input_errors)
            for offset in range(index, len(items)):
                act = items[offset]
                if _is_fixed(act):
                    if any(not _is_fixed(later) for later in items[offset + 1:]):
                        input_errors.append(_input(
                            f"平移范围中间有固定项「{act.get('name') or act.get('id')}」，后面还有可移动活动；请缩小范围或先说明固定项是否也要调整。",
                            "FIXED_RANGE_CONFLICT",
                            ["delta_min"],
                        ))
                    break
                start_s = _parse_clock(act.get("start"))
                end_s = _parse_clock(act.get("end") or act.get("start"))
                if start_s is None or end_s is None:
                    input_errors.append(_input(f"「{act.get('name') or act.get('id')}」原时间格式不正确。", "INVALID_CLOCK", ["start"]))
                    break
                act_end_day = int(act.get("end_day") or day)
                act_duration = (act_end_day - day) * schedule.DAY + end_s - start_s
                if act_duration < 0:
                    input_errors.append(_input(f"「{act.get('name') or act.get('id')}」原时间格式不正确。", "INVALID_CLOCK", ["start"]))
                    break
                new_start_abs = (day - 1) * schedule.DAY + start_s + delta_s
                if new_start_abs < 0:
                    input_errors.append(_input("整段平移会跨到前一天，当前暂不支持，行程未改。", "CROSS_DAY_UNSUPPORTED", ["delta_min"]))
                    break
                new_start_day = new_start_abs // schedule.DAY + 1
                new_start_local = new_start_abs % schedule.DAY
                new_end_abs = new_start_abs + act_duration
                new_end_day = new_end_abs // schedule.DAY + 1
                new_end_local = new_end_abs % schedule.DAY
                if new_end_day > max_day or new_start_day > max_day:
                    input_errors.append(_input("整段平移会越过这趟行程的最后一天，当前暂不支持，行程未改。", "CROSS_DAY_UNSUPPORTED", ["delta_min"]))
                    break
                chain.append((act, new_start_day, new_start_local, new_end_day, new_end_local))
            if len(input_errors) == before_error_count and chain:
                # 同一天内的站保持原相对顺序（不偷偷重排掩盖顺序冲突）；越过午夜的站迁到新日期。
                source_list = working_lists.get(day) or []
                destination_days: set[int] = set()
                for act, new_start_day, new_start_local, new_end_day, new_end_local in chain:
                    act_id = str(act.get("id") or "")
                    act["day"] = new_start_day
                    act["start"] = _clock_text(new_start_local)
                    act["end"] = _clock_text(new_end_local) if new_end_local else "00:00"
                    if new_end_day != new_start_day:
                        act["end_day"] = new_end_day
                    elif act.get("end_day") is not None:
                        act["end_day"] = new_start_day
                    if _is_lodging(act):
                        act["checkin_time"] = act["start"]
                    if new_start_day != day:
                        source_list[:] = [row for row in source_list if row is not act and str(row.get("id") or "") != act_id]
                        working_lists.setdefault(new_start_day, []).append(act)
                        destination_days.add(new_start_day)
                    direct_reason[act_id] = "shift_after"
                for new_day in destination_days:
                    working_lists[new_day].sort(key=lambda row: _parse_clock(row.get("start")) if _parse_clock(row.get("start")) is not None else 0)
            continue

    if input_errors:
        return _empty_result(base_plan, base_snapshot, input_errors=input_errors, policy_value=policy_value, goal=goal)

    if fixed_issues:
        return _blocked_result(base_plan, base_snapshot, fixed_issues, policy_value, goal, now_ts)

    if goal.get("reorder"):
        # 智能重排已重新计算所有活动的开始时间，这里按新时间恢复同日先后顺序，
        # 仅影响显式声明 reorder 的重排提案，普通单点改期仍沿用原有顺序约束。
        for day_key in list(working_lists):
            working_lists[day_key].sort(
                key=lambda row: (
                    _parse_clock(row.get("start")) if _parse_clock(row.get("start")) is not None else 0,
                    str(row.get("id") or ""),
                )
            )

    # 构建基础与候选单日时间线。
    all_acts_flat = [item for items in working_lists.values() for item in items]
    added_for_geo = [item for item in all_acts_flat if str(item.get("status") or "") != "cancelled"]
    additions_from_goal = [item for item in (goal.get("add_activities") or []) if isinstance(item, dict)]
    geo_mode = _geo_mode(runtime, owner_id, trip_id, list(base_plan.get("activities") or []) + additions_from_goal)
    legacy = not geo_mode

    def convert_days(lists: dict[int, list[dict]]):
        rows_by_day: dict[int, list[schedule.Stop]] = {}
        meta_by_id: dict[str, dict] = {}
        rows_map: dict[str, schedule.Stop] = {}
        problems: list[schedule.Issue] = []
        for day, items in lists.items():
            if day < 1 or day > max_day:
                continue  # 行程前/行程后的固定交通或住宿不参与逐日时间线冲突检查
            if day_filter is not None and day != day_filter:
                continue
            rows: list[schedule.Stop] = []
            for act in items:
                try:
                    stop, meta = _build_stop(act, day, default_buffer_s=default_buffer_s, legacy=legacy)
                except ConvertError as exc:
                    problems.append(schedule.Issue(exc.code, (exc.activity_id,)))
                    continue
                rows.append(stop)
                meta_by_id[stop.id] = meta
                rows_map[stop.id] = stop
            rows_by_day[day] = rows
        return rows_by_day, meta_by_id, rows_map, problems

    base_lists = copy.deepcopy(day_lists)
    base_rows_by_day, base_meta, base_rows_map, base_convert_issues = convert_days(base_lists)
    cand_rows_by_day, cand_meta, cand_rows_map, cand_convert_issues = convert_days(working_lists)

    # 目标日期还未在 base 中（例如整个新增到某天）时也要检查。
    if day_filter is not None and day_filter not in base_rows_by_day:
        base_rows_by_day[day_filter] = []
        cand_rows_by_day[day_filter] = []
    convert_issues = base_convert_issues + cand_convert_issues
    if convert_issues:
        # 原有跨日等无法规范化的数据只作为阻断问题，不猜测重排。
        issues = []
        for issue in convert_issues:
            issues.append({
                "code": issue.code or "INVALID_ROW",
                "day": day_filter or 1,
                "activity_ids": list(issue.ids),
                "names": [
                    (cand_rows_map.get(item).name if cand_rows_map.get(item) else "")
                    or (base_snapshot.get(item) or {}).get("name")
                    or item
                    for item in issue.ids
                ],
                "blocking": True,
                "message": f"活动时间或格式无法规范化（{issue.code}）。",
            })
        return {
            **_empty_result(base_plan, base_snapshot, input_errors=[], policy_value=policy_value, goal=goal, verdict="blocked"),
            "issues": issues,
            "conflicts": issues,
        }

    # 获取本候选涉及的路程证据（事务外，经现有网关）。
    leg_cache = leg_cache if leg_cache is not None else {}
    poi_cache: dict = {}
    legs: dict[tuple[str, str, str], schedule.Leg] = {}
    evidence: list[dict] = []
    unverified_edges: list[dict] = []
    expiries: list[datetime] = []
    lookups = 0
    evidence_key = evidence_key or uuid.uuid4().hex[:10]
    working_acts_by_id = {str(item.get("id") or ""): item for items in working_lists.values() for item in items}

    if legacy:
        for day, rows in list(cand_rows_by_day.items()) + list(base_rows_by_day.items()):
            for a, b in zip(rows, rows[1:]):
                legs[(a.exit, b.entry, b.mode_in)] = schedule.Leg(0, 2**31 - 1, 0, schedule.DAY, "legacy")
        for records in (_timeline_records(cand_rows_by_day, working_acts_by_id), _timeline_records(base_rows_by_day, base_snapshot)):
            for ra, rb in zip(records, records[1:]):
                if _within_day_adjacent(ra, rb):
                    continue
                a, b = ra["stop"], rb["stop"]
                legs[(a.exit, b.entry, b.mode_in)] = schedule.Leg(0, 2**31 - 1, 0, schedule.DAY, "legacy")
    else:
        seen_evidence: set[tuple] = set()
        for day, rows in cand_rows_by_day.items():
            for a, b in zip(rows, rows[1:]):
                if a.exit == b.entry:
                    edge_key = (a.id, b.id, "same")
                    if edge_key not in seen_evidence:
                        seen_evidence.add(edge_key)
                        evidence.append({
                            "from_id": a.id,
                            "to_id": b.id,
                            "from_name": a.name,
                            "to_name": b.name,
                            "duration_s": 0,
                            "distance_m": 0,
                            "provider": "same_point",
                            "source_ref": "same_point",
                            "observed_at": "",
                            "valid_until": "",
                            "day": day,
                            "verified_same_point": True,
                        })
                    continue
                if b.mode_in not in MODE_OPERATION:
                    unverified_edges.append({
                        "day": day,
                        "from_id": a.id,
                        "to_id": b.id,
                        "from_name": a.name,
                        "to_name": b.name,
                        "mode": b.mode_in,
                        "mode_label": b.mode_in,
                        "reason": "MODE_UNSUPPORTED",
                    })
                    continue
                from_ep = cand_meta.get(a.id, {}).get("exit") or {}
                to_ep = cand_meta.get(b.id, {}).get("entry") or {}
                bucket = int(a.end // 1800)
                leg_mode = _normalize_mode(b.mode_in)
                operation = MODE_OPERATION[leg_mode]
                cache_key = (
                    str(trip_id or ""),
                    str(getattr(runtime, "profile", "fixture")),
                    str(from_ep.get("route_ref") or ""),
                    str(to_ep.get("route_ref") or ""),
                    bucket,
                    operation,
                )
                cached = leg_cache.get(cache_key) if isinstance(leg_cache, dict) else None
                leg = None
                fail = ""
                if isinstance(cached, dict) and isinstance(cached.get("valid_until_dt"), datetime) and cached["valid_until_dt"] > now_dt:
                    leg = cached
                else:
                    if lookups >= MAX_ROUTE_LOOKUPS:
                        fail = "LOOKUP_LIMIT"
                    else:
                        lookups += 1
                        leg, fail = _lookup_route(
                            runtime,
                            owner_id,
                            trip_id,
                            from_ep,
                            to_ep,
                            bucket,
                            plan_city,
                            now_dt,
                            f"{evidence_key}-{lookups}",
                            poi_cache,
                            leg_mode,
                        )
                        if leg is not None and isinstance(leg_cache, dict):
                            leg_cache[cache_key] = leg
                if leg is not None:
                    legs[(a.exit, b.entry, b.mode_in)] = schedule.Leg(
                        int(leg["duration_s"]),
                        int(leg["valid_until_dt"].timestamp()),
                        0,
                        schedule.DAY,
                        str(leg.get("provider") or "route"),
                    )
                    expiries.append(leg["valid_until_dt"])
                    edge_key = (a.id, b.id, bucket, operation)
                    if edge_key not in seen_evidence:
                        seen_evidence.add(edge_key)
                        evidence.append({
                            "from_id": a.id,
                            "to_id": b.id,
                            "from_name": a.name,
                            "to_name": b.name,
                            "duration_s": int(leg["duration_s"]),
                            "distance_m": leg.get("distance_m"),
                            "mode": leg.get("mode") or leg_mode,
                            "mode_label": leg.get("mode_label") or MODE_LABEL.get(leg_mode, leg_mode),
                            "provider": leg.get("provider"),
                            "source_ref": leg.get("source_ref"),
                            "observed_at": leg.get("observed_at"),
                            "valid_until": leg.get("valid_until"),
                            "day": day,
                            "from_ref": from_ep.get("route_ref"),
                            "to_ref": to_ep.get("route_ref"),
                        })
                else:
                    unverified_edges.append({
                        "day": day,
                        "from_id": a.id,
                        "to_id": b.id,
                        "from_name": a.name,
                        "to_name": b.name,
                        "mode": leg_mode,
                        "mode_label": MODE_LABEL.get(leg_mode, leg_mode),
                        "from_ref": from_ep.get("route_ref"),
                        "to_ref": to_ep.get("route_ref"),
                        "reason": fail or "ROUTE_UNKNOWN",
                    })

        # 跨日相邻边（含跨午夜活动与次日首站、前一日末站与次日首站）同样需要证据。
        for ra, rb in zip(_timeline_records(cand_rows_by_day, working_acts_by_id), _timeline_records(cand_rows_by_day, working_acts_by_id)[1:]):
            if _within_day_adjacent(ra, rb):
                continue
            a, b = ra["stop"], rb["stop"]
            day = rb["day"]
            if a.exit == b.entry:
                edge_key = (a.id, b.id, "same")
                if edge_key not in seen_evidence:
                    seen_evidence.add(edge_key)
                    evidence.append({
                        "from_id": a.id,
                        "to_id": b.id,
                        "from_name": a.name,
                        "to_name": b.name,
                        "duration_s": 0,
                        "distance_m": 0,
                        "provider": "same_point",
                        "source_ref": "same_point",
                        "observed_at": "",
                        "valid_until": "",
                        "day": day,
                        "verified_same_point": True,
                    })
                continue
            if b.mode_in not in MODE_OPERATION:
                unverified_edges.append({
                    "day": day,
                    "from_id": a.id,
                    "to_id": b.id,
                    "from_name": a.name,
                    "to_name": b.name,
                    "mode": b.mode_in,
                    "mode_label": b.mode_in,
                    "reason": "MODE_UNSUPPORTED",
                })
                continue
            from_ep = cand_meta.get(a.id, {}).get("exit") or {}
            to_ep = cand_meta.get(b.id, {}).get("entry") or {}
            local_end = ra["abs_end"] % schedule.DAY
            bucket = int(local_end // 1800)
            leg_mode = _normalize_mode(b.mode_in)
            operation = MODE_OPERATION[leg_mode]
            cache_key = (
                str(trip_id or ""),
                str(getattr(runtime, "profile", "fixture")),
                str(from_ep.get("route_ref") or ""),
                str(to_ep.get("route_ref") or ""),
                bucket,
                operation,
            )
            cached = leg_cache.get(cache_key) if isinstance(leg_cache, dict) else None
            leg = None
            fail = ""
            if isinstance(cached, dict) and isinstance(cached.get("valid_until_dt"), datetime) and cached["valid_until_dt"] > now_dt:
                leg = cached
            else:
                if lookups >= MAX_ROUTE_LOOKUPS:
                    fail = "LOOKUP_LIMIT"
                else:
                    lookups += 1
                    leg, fail = _lookup_route(
                        runtime,
                        owner_id,
                        trip_id,
                        from_ep,
                        to_ep,
                        bucket,
                        plan_city,
                        now_dt,
                        f"{evidence_key}-{lookups}",
                        poi_cache,
                        leg_mode,
                    )
                    if leg is not None and isinstance(leg_cache, dict):
                        leg_cache[cache_key] = leg
            if leg is not None:
                legs[(a.exit, b.entry, b.mode_in)] = schedule.Leg(
                    int(leg["duration_s"]),
                    int(leg["valid_until_dt"].timestamp()),
                    0,
                    schedule.DAY,
                    str(leg.get("provider") or "route"),
                )
                expiries.append(leg["valid_until_dt"])
                edge_key = (a.id, b.id, bucket, operation)
                if edge_key not in seen_evidence:
                    seen_evidence.add(edge_key)
                    evidence.append({
                        "from_id": a.id,
                        "to_id": b.id,
                        "from_name": a.name,
                        "to_name": b.name,
                        "duration_s": int(leg["duration_s"]),
                        "distance_m": leg.get("distance_m"),
                        "mode": leg.get("mode") or leg_mode,
                        "mode_label": leg.get("mode_label") or MODE_LABEL.get(leg_mode, leg_mode),
                        "provider": leg.get("provider"),
                        "source_ref": leg.get("source_ref"),
                        "observed_at": leg.get("observed_at"),
                        "valid_until": leg.get("valid_until"),
                        "day": day,
                        "from_ref": from_ep.get("route_ref"),
                        "to_ref": to_ep.get("route_ref"),
                    })
            else:
                unverified_edges.append({
                    "day": day,
                    "from_id": a.id,
                    "to_id": b.id,
                    "from_name": a.name,
                    "to_name": b.name,
                    "mode": leg_mode,
                    "mode_label": MODE_LABEL.get(leg_mode, leg_mode),
                    "from_ref": from_ep.get("route_ref"),
                    "to_ref": to_ep.get("route_ref"),
                    "reason": fail or "ROUTE_UNKNOWN",
                })

        # 原计划相邻边的证据也补齐，用来区分原有冲突、本次引入、加重和已解决。
        if changes:
            for day, rows in base_rows_by_day.items():
                for a, b in zip(rows, rows[1:]):
                    if a.exit == b.entry:
                        continue
                    key = (a.exit, b.entry, b.mode_in)
                    if key in legs or b.mode_in not in MODE_OPERATION:
                        continue
                    from_ep = base_meta.get(a.id, {}).get("exit") or {}
                    to_ep = base_meta.get(b.id, {}).get("entry") or {}
                    bucket = int(a.end // 1800)
                    leg_mode = _normalize_mode(b.mode_in)
                    operation = MODE_OPERATION[leg_mode]
                    cache_key = (
                        str(trip_id or ""),
                        str(getattr(runtime, "profile", "fixture")),
                        str(from_ep.get("route_ref") or ""),
                        str(to_ep.get("route_ref") or ""),
                        bucket,
                        operation,
                    )
                    cached = leg_cache.get(cache_key) if isinstance(leg_cache, dict) else None
                    leg = None
                    if isinstance(cached, dict) and isinstance(cached.get("valid_until_dt"), datetime) and cached["valid_until_dt"] > now_dt:
                        leg = cached
                    elif lookups < MAX_ROUTE_LOOKUPS:
                        lookups += 1
                        leg, _fail = _lookup_route(
                            runtime,
                            owner_id,
                            trip_id,
                            from_ep,
                            to_ep,
                            bucket,
                            plan_city,
                            now_dt,
                            f"{evidence_key}-base-{lookups}",
                            poi_cache,
                            leg_mode,
                        )
                        if leg is not None and isinstance(leg_cache, dict):
                            leg_cache[cache_key] = leg
                    if leg is not None:
                        legs[key] = schedule.Leg(
                            int(leg["duration_s"]),
                            int(leg["valid_until_dt"].timestamp()),
                            0,
                            schedule.DAY,
                            str(leg.get("provider") or "route"),
                        )
            base_timeline = _timeline_records(base_rows_by_day, base_snapshot)
            for ra, rb in zip(base_timeline, base_timeline[1:]):
                if _within_day_adjacent(ra, rb):
                    continue
                a, b = ra["stop"], rb["stop"]
                if a.exit == b.entry:
                    continue
                key = (a.exit, b.entry, b.mode_in)
                if key in legs or b.mode_in not in MODE_OPERATION:
                    continue
                from_ep = base_meta.get(a.id, {}).get("exit") or {}
                to_ep = base_meta.get(b.id, {}).get("entry") or {}
                local_end = ra["abs_end"] % schedule.DAY
                bucket = int(local_end // 1800)
                leg_mode = _normalize_mode(b.mode_in)
                operation = MODE_OPERATION[leg_mode]
                cache_key = (
                    str(trip_id or ""),
                    str(getattr(runtime, "profile", "fixture")),
                    str(from_ep.get("route_ref") or ""),
                    str(to_ep.get("route_ref") or ""),
                    bucket,
                    operation,
                )
                cached = leg_cache.get(cache_key) if isinstance(leg_cache, dict) else None
                leg = None
                if isinstance(cached, dict) and isinstance(cached.get("valid_until_dt"), datetime) and cached["valid_until_dt"] > now_dt:
                    leg = cached
                elif lookups < MAX_ROUTE_LOOKUPS:
                    lookups += 1
                    leg, _fail = _lookup_route(
                        runtime,
                        owner_id,
                        trip_id,
                        from_ep,
                        to_ep,
                        bucket,
                        plan_city,
                        now_dt,
                        f"{evidence_key}-base-{lookups}",
                        poi_cache,
                        leg_mode,
                    )
                    if leg is not None and isinstance(leg_cache, dict):
                        leg_cache[cache_key] = leg
                if leg is not None:
                    legs[key] = schedule.Leg(
                        int(leg["duration_s"]),
                        int(leg["valid_until_dt"].timestamp()),
                        0,
                        schedule.DAY,
                        str(leg.get("provider") or "route"),
                    )

    # 记录未重排前的直接候选，供比较和 reflow 选项使用。
    direct_rows_by_day = {day: list(rows) for day, rows in cand_rows_by_day.items()}
    first_diff_by_day: dict[int, int | None] = {}
    for day in cand_rows_by_day:
        first_diff_by_day[day] = _first_diff_index(base_rows_by_day.get(day) or [], direct_rows_by_day.get(day) or [])
    applied_reflow_ids: set[str] = set()
    if policy_value == "reflow" and changes and not any(change["kind"] == "shift_after" for change in changes):
        moved = _reflow_multi_day(
            cand_rows_by_day,
            first_diff_by_day,
            legs,
            now_ts,
            explicit_ids,
            working_acts_by_id,
            max_day,
        )
        applied_reflow_ids.update(item for item in moved if item not in direct_reason)

    # 将重排后的时间写回候选活动字典。
    candidate_acts_by_id = {str(item.get("id") or ""): item for items in working_lists.values() for item in items}
    for day, rows in cand_rows_by_day.items():
        for stop in rows:
            act = candidate_acts_by_id.get(stop.id)
            if act is None:
                continue
            # 未跨日且在单日范围内才写回；跨日固定项保留原字段。
            act_day = int(act.get("day") or 1)
            if stop.end < schedule.DAY and int(act.get("end_day") or act_day) == act_day:
                old_start_s = _parse_clock(act.get("start"))
                old_end_s = _parse_clock(act.get("end") or act.get("start"))
                if old_start_s != stop.start or old_end_s != stop.end:
                    _set_activity_time(act, stop.start, stop.end)

    # 扫描各天并收集冲突。
    all_issues: list[schedule.Issue] = []
    issue_days: dict[tuple, int] = {}
    gap_map: dict[tuple[str, str], int] = {}
    rows_by_day_for_scan = cand_rows_by_day
    for day, rows in rows_by_day_for_scan.items():
        for issue in _scan_day(rows, legs, now_ts):
            all_issues.append(issue)
            issue_days[(issue.code, tuple(issue.ids), issue.short_s, issue.latest_start)] = day
    for day, issue, gap in _scan_cross_day(_timeline_records(rows_by_day_for_scan, candidate_acts_by_id), legs, now_ts):
        gap_map[tuple(issue.ids[:2])] = gap
        all_issues.append(issue)
        issue_days[(issue.code, tuple(issue.ids), issue.short_s, issue.latest_start)] = day

    candidate_rows_map: dict[str, schedule.Stop] = {}
    for rows in rows_by_day_for_scan.values():
        for stop in rows:
            candidate_rows_map[stop.id] = stop

    base_rows_map: dict[str, schedule.Stop] = {}
    for rows in base_rows_by_day.values():
        for stop in rows:
            base_rows_map[stop.id] = stop
    baseline_issues: list[tuple[int, schedule.Issue]] = []
    base_gap_map: dict[tuple[str, str], int] = {}
    if changes:
        for day, rows in base_rows_by_day.items():
            for issue in _scan_day(rows, legs, now_ts):
                baseline_issues.append((day, issue))
        for day, issue, gap in _scan_cross_day(_timeline_records(base_rows_by_day, base_snapshot), legs, now_ts):
            base_gap_map[tuple(issue.ids[:2])] = gap
            baseline_issues.append((day, issue))
    baseline_by_key: dict[tuple[str, tuple[str, ...]], schedule.Issue] = {}
    baseline_days: dict[tuple[str, tuple[str, ...]], int] = {}
    for day, issue in baseline_issues:
        key = (issue.code, tuple(issue.ids))
        baseline_days[key] = day
        previous = baseline_by_key.get(key)
        if previous is None or (issue.short_s is not None and (previous.short_s is None or issue.short_s > previous.short_s)):
            baseline_by_key[key] = issue

    conflicts: list[dict] = []
    for issue in all_issues:
        day = issue_days.get((issue.code, tuple(issue.ids), issue.short_s, issue.latest_start), 1)
        detail_names = [
            candidate_rows_map.get(item).name if candidate_rows_map.get(item) else base_snapshot.get(item, {}).get("name") or item
            for item in issue.ids
        ]
        key = (issue.code, tuple(issue.ids))
        previous = baseline_by_key.get(key) if changes else None
        if not changes:
            relation = "pre_existing"
        elif previous is None:
            relation = "introduced"
        elif issue.short_s is not None and previous.short_s is not None and issue.short_s > previous.short_s:
            relation = "worsened"
        elif issue.short_s is not None and previous.short_s is not None and issue.short_s < previous.short_s:
            relation = "improved"
        else:
            relation = "pre_existing"
        conflicts.append({
            "code": issue.code,
            "day": day,
            "activity_ids": list(issue.ids),
            "names": detail_names,
            "short_s": issue.short_s,
            "short_minutes": None if issue.short_s is None else (int(issue.short_s) + 59) // 60,
            "latest_start": _clock_text(issue.latest_start) if issue.latest_start is not None else None,
            "blocking": issue.code not in {"ROUTE_UNKNOWN", "BUFFER_UNKNOWN"},
            "relation": relation,
            "message": _issue_message(issue, candidate_rows_map, evidence, gap_map),
        })
    # 每个未知路段补上具体位置和原因。
    for conflict in conflicts:
        if conflict["code"] != "ROUTE_UNKNOWN":
            continue
        for edge in unverified_edges:
            if list(conflict["activity_ids"]) == [edge.get("from_id"), edge.get("to_id")]:
                conflict["edge"] = edge
    conflict_keys = {(item["code"], tuple(item["activity_ids"])) for item in conflicts}
    baseline_payload = [
        {
            "code": issue.code,
            "day": baseline_days.get((issue.code, tuple(issue.ids)), 1),
            "activity_ids": list(issue.ids),
            "names": [
                base_rows_map.get(item).name if base_rows_map.get(item) else base_snapshot.get(item, {}).get("name") or item
                for item in issue.ids
            ],
            "short_s": issue.short_s,
            "latest_start": _clock_text(issue.latest_start) if issue.latest_start is not None else None,
            "message": _issue_message(issue, base_rows_map, [], base_gap_map),
        }
        for issue in baseline_by_key.values()
    ]
    resolved_conflicts = [item for item in baseline_payload if (item["code"], tuple(item["activity_ids"])) not in conflict_keys]

    hard_conflicts = [item for item in conflicts if item.get("blocking")]
    if hard_conflicts:
        verdict = "blocked"
    elif conflicts:
        verdict = "unverified"
    else:
        verdict = "timing_ok"

    # 差异：按原顺序和新增顺序列出所有时间/增删变化。
    diff_changes: list[dict] = []
    candidate_acts = candidate_acts_by_id
    ordered_ids: list[str] = []
    for day in sorted(working_lists):
        for item in working_lists.get(day) or []:
            act_id = str(item.get("id") or "")
            if act_id and act_id not in ordered_ids:
                ordered_ids.append(act_id)
    # 移除的活动排在后面作为删除差异。
    for act_id in removed_ids:
        if act_id not in ordered_ids:
            ordered_ids.append(act_id)
    for act_id in base_snapshot:
        if act_id not in ordered_ids and act_id not in candidate_acts:
            ordered_ids.append(act_id)
    for act_id in ordered_ids:
        before_act = base_snapshot.get(act_id)
        after_act = candidate_acts.get(act_id)
        if before_act is None and after_act is None:
            continue
        before_time = _activity_time_snapshot(before_act) if before_act else None
        after_time = _activity_time_snapshot(after_act) if after_act else None
        if before_time == after_time and before_act is not None and after_act is not None:
            continue
        reason = direct_reason.get(act_id)
        if reason is None:
            reason = "add" if before_act is None else "remove" if after_act is None else "reflow"
            if after_act is not None and before_act is not None and act_id in applied_reflow_ids:
                reason = "reflow"
            elif after_act is not None and before_act is not None:
                reason = "reflow"
        if reason == "remove":
            day_value = _act_day(before_act) if before_act else 1
        else:
            day_value = _act_day(after_act) if after_act else 1
        diff_changes.append({
            "activity_id": act_id,
            "name": (after_act or before_act or {}).get("name") or act_id,
            "day": day_value,
            "change": reason,
            "before": _snapshot_payload(before_act),
            "after": _snapshot_payload(after_act),
        })

    if changes and not diff_changes and not conflicts and not fixed_issues:
        input_errors.append(_input("这次变更没有产生任何实际改动。", "NO_CHANGE", []))
        return _empty_result(base_plan, base_snapshot, input_errors=input_errors, policy_value=policy_value, goal=goal)

    affected = [
        {"activity_id": item["activity_id"], "name": item["name"], "change": item["change"], "before": item["before"], "after": item["after"]}
        for item in diff_changes
        if item["change"] in {"reflow", "shift_after", "reschedule", "resize"}
    ]

    # 候选计划写回（保留其它字段）。
    candidate_plan = copy.deepcopy(base_plan)
    ordered_acts: list[dict] = []
    for day in sorted(working_lists):
        for item in working_lists[day]:
            ordered_acts.append(copy.deepcopy(item))
    candidate_plan["activities"] = sort_activities(ordered_acts)
    candidate_plan.pop("conflict", None)

    # 可替代方案：strict 失败时计算合法 reflow；必要时给出缩短时长或提前改期上界。
    options: list[dict] = []
    if collect_options and verdict != "timing_ok" and changes and not any(change["kind"] == "shift_after" for change in changes):
        if policy_value == "strict" and verdict == "blocked":
            reflow_rows = {day: list(rows) for day, rows in direct_rows_by_day.items()}
            for day, rows in reflow_rows.items():
                _reflow_day(rows, first_diff_by_day.get(day), legs, now_ts, explicit_ids)
            reflow_issues: list[schedule.Issue] = []
            for day, rows in reflow_rows.items():
                reflow_issues.extend(_scan_day(rows, legs, now_ts))
            if _state(reflow_issues) == "timing_ok":
                strict_map = {}
                for rows in direct_rows_by_day.values():
                    for stop in rows:
                        strict_map[stop.id] = stop
                reflow_map = {stop.id: stop for rows in reflow_rows.values() for stop in rows}
                moved = []
                for act_id, stop in reflow_map.items():
                    old_stop = strict_map.get(act_id)
                    if old_stop and (old_stop.start != stop.start or old_stop.end != stop.end):
                        moved.append({
                            "activity_id": act_id,
                            "name": stop.name,
                            "change": "reflow",
                            "before": {"start": _clock_text(old_stop.start), "end": _clock_text(old_stop.end)},
                            "after": {"start": _clock_text(stop.start), "end": _clock_text(stop.end)},
                        })
                if moved:
                    options.append({
                        "policy": "reflow",
                        "kind": "reflow",
                        "verdict": "timing_ok",
                        "affected": moved,
                        "summary": "改用 reflow 可保留这次改动，但会顺延：" + "、".join(
                            f"{item['name']} {item['before']['start']}→{item['after']['start']}" for item in moved
                        ),
                    })
        # 缩短新增活动或调整时长的最大可行分钟数（按当前策略重新评估，reflow 会再次顺延后续站）。
        target_change = next((change for change in changes if change["kind"] in {"add", "resize"}), None)
        if target_change is not None and verdict == "blocked":
            target_id = None
            added_seconds = None
            if target_change["kind"] == "add":
                for act_id, snap in added_snapshots.items():
                    target_id = act_id
                    added_seconds = _parse_clock(snap.get("end")) - _parse_clock(snap.get("start"))
                    break
            else:
                target_id = str(target_change.get("target") or "")
                target_act = candidate_acts.get(target_id)
                if target_act:
                    added_seconds = _parse_clock(target_act.get("end")) - _parse_clock(target_act.get("start"))
            if target_id and added_seconds and added_seconds > 0:
                original_minutes = max(1, (int(added_seconds) + 59) // 60)
                target_day = int(candidate_acts.get(target_id, {}).get("day") or 1)
                direct_target_rows = direct_rows_by_day.get(target_day) or []
                target_stop = next((row for row in direct_target_rows if row.id == target_id), None)
                if target_stop is not None:
                    best = 0
                    for minutes in range(1, original_minutes):
                        trial_days = {day: list(rows) for day, rows in direct_rows_by_day.items()}
                        trial_rows = trial_days[target_day]
                        for index, row in enumerate(trial_rows):
                            if row.id == target_id:
                                trial_rows[index] = replace(row, end=row.start + minutes * 60)
                                break
                        if policy_value == "reflow":
                            for day, rows in trial_days.items():
                                _reflow_day(rows, first_diff_by_day.get(day), legs, now_ts, explicit_ids)
                        trial_issues: list[schedule.Issue] = []
                        for rows in trial_days.values():
                            trial_issues.extend(_scan_day(rows, legs, now_ts))
                        if _state(trial_issues) == "timing_ok":
                            best = minutes
                    if best > 0:
                        if policy_value == "reflow":
                            summary = f"把停留时长缩短到 {best} 分钟并按 reflow 顺延后续活动可以满足约束。"
                        else:
                            summary = f"把停留时长缩短到 {best} 分钟可以按原时段完成。"
                        options.append({
                            "policy": policy_value,
                            "kind": "shorter_duration",
                            "verdict": "timing_ok",
                            "activity_id": target_id,
                            "duration_min": best,
                            "summary": summary,
                        })
        # 改期冲突时给出不晚于当前请求的最近可行开始时间。
        if target_change is not None and target_change["kind"] == "reschedule" and verdict == "blocked":
            target_id = str(target_change.get("target") or "")
            target_act = candidate_acts.get(target_id)
            if target_act and target_id in cand_rows_map:
                target_day = int(target_act.get("day") or 1)
                target_rows = cand_rows_by_day.get(target_day) or []
                requested_start = _parse_clock(target_act.get("start"))
                duration = _parse_clock(target_act.get("end")) - requested_start
                if requested_start is not None:
                    for delta in range(60, min(requested_start, 720 * 60) + 1, 60):
                        trial_start = requested_start - delta
                        trial = list(target_rows)
                        for index, row in enumerate(trial):
                            if row.id == target_id:
                                trial[index] = replace(row, start=trial_start, end=trial_start + duration)
                                break
                        if _state(_scan_day(trial, legs, now_ts)) == "timing_ok":
                            options.append({
                                "policy": "strict",
                                "kind": "earlier_start",
                                "verdict": "timing_ok",
                                "activity_id": target_id,
                                "start": _clock_text(trial_start),
                                "summary": f"改到 {_clock_text(trial_start)} 可以避开冲突。",
                            })
                            break

    final_options = options[:4]
    for index, option in enumerate(final_options, start=1):
        option["option_id"] = f"opt-{index}"
    evidence_expires_at = min(expiries).isoformat() if expiries else ""
    return {
        "verdict": verdict,
        "state": verdict,
        "policy": policy_value,
        "issues": conflicts,
        "conflicts": conflicts,
        "unverified_edges": unverified_edges,
        "baseline_conflicts": baseline_payload,
        "resolved_conflicts": resolved_conflicts,
        "evidence": evidence,
        "evidence_expires_at": evidence_expires_at,
        "changes": diff_changes,
        "affected": affected,
        "options": final_options,
        "input_errors": [],
        "candidate": candidate_plan,
        "lodging_stays": _lodging_stays(candidate_plan),
        "legacy_mode": legacy,
        "lookups": lookups,
    }


def _empty_result(base_plan: dict, base_snapshot: dict, *, input_errors: list[dict], policy_value: str, goal: dict, verdict: str = "needs_input") -> dict:
    return {
        "verdict": verdict,
        "state": verdict,
        "policy": policy_value,
        "issues": [],
        "conflicts": [],
        "unverified_edges": [],
        "evidence": [],
        "evidence_expires_at": "",
        "changes": [],
        "affected": [],
        "options": [],
        "input_errors": input_errors,
        "candidate": copy.deepcopy(base_plan),
        "legacy_mode": False,
        "lookups": 0,
    }


def _blocked_result(base_plan: dict, base_snapshot: dict, fixed_issues: list[dict], policy_value: str, goal: dict, now_ts: int) -> dict:
    return {
        "verdict": "blocked",
        "state": "blocked",
        "policy": policy_value,
        "issues": fixed_issues,
        "conflicts": fixed_issues,
        "unverified_edges": [],
        "evidence": [],
        "evidence_expires_at": "",
        "changes": [],
        "affected": [],
        "options": [],
        "input_errors": [],
        "candidate": copy.deepcopy(base_plan),
        "legacy_mode": False,
        "lookups": 0,
    }


def describe_result(result: dict) -> str:
    "把检查结果压成给模型和用户看的短句。"
    verdict = str(result.get("verdict") or result.get("state") or "")
    if verdict == "timing_ok":
        changes = result.get("changes") or []
        if changes:
            lines = []
            for item in changes:
                before = item.get("before") or {}
                after = item.get("after") or {}
                if item.get("change") == "remove":
                    lines.append(f"取消「{item.get('name')}」")
                elif item.get("change") == "add":
                    lines.append(f"新增「{item.get('name')}」{after.get('start') or ''}-{after.get('end') or ''}")
                else:
                    lines.append(f"「{item.get('name')}」{before.get('start') or ''}→{after.get('start') or ''}")
            return "时间与路程检查通过：" + "；".join(lines) + "。"
        return "时间与路程检查通过。"
    if verdict == "needs_input":
        errors = result.get("input_errors") or []
        return "还需要补充信息：" + "；".join(str(item.get("message") or item.get("code")) for item in errors[:3])
    if verdict == "unverified":
        conflicts = result.get("conflicts") or []
        messages = [str(item.get("message") or item.get("code")) for item in conflicts if not item.get("blocking")]
        return "暂时无法核实路程/预留：" + "；".join(messages[:3])
    conflicts = result.get("conflicts") or []
    messages = [str(item.get("message") or item.get("code")) for item in conflicts][:4]
    text = "行程存在冲突：" + "；".join(messages)
    options = result.get("options") or []
    if options:
        summaries = [str(item.get("summary") or "") for item in options if item.get("summary")]
        if summaries:
            text += "。可选方案：" + "；".join(summaries[:3])
    return text


def summarize_context(ctx) -> dict:
    """作用：为统一上下文提供紧凑的行程摘要，不触发网络查询。"""
    plan = (ctx.plan_record or {}).get("plan") if isinstance(ctx.plan_record, dict) else None
    if not isinstance(plan, dict):
        return {}
    activities = []
    for item in plan.get("activities") or []:
        if not isinstance(item, dict) or str(item.get("status") or "") == "cancelled":
            continue
        activities.append({
            "id": item.get("id"),
            "name": item.get("name"),
            "day": item.get("day"),
            "start": item.get("start"),
            "end": item.get("end"),
            "status": item.get("status"),
            "fixed": bool(_fixed_reason(item)),
            "fixed_reason": _fixed_reason(item) or None,
            "location_known": bool(_coords_text(item.get("location") or item.get("lnglat")) or item.get("poi_ref") or item.get("ref")),
        })
    payload = {"revision": ctx.revision, "activities": activities}
    cached = getattr(ctx, "_itinerary_evidence", None)
    if isinstance(cached, dict) and cached.get("revision") == ctx.revision:
        payload["last_check"] = {
            "verdict": cached.get("verdict"),
            "policy": cached.get("policy"),
            "conflicts": [
                {"code": item.get("code"), "activity_ids": item.get("activity_ids"), "message": item.get("message")}
                for item in (cached.get("conflicts") or [])[:4]
            ],
            "affected": cached.get("affected") or [],
            "legs": [
                {
                    "from_id": leg.get("from_id"),
                    "to_id": leg.get("to_id"),
                    "duration_s": leg.get("duration_s"),
                    "observed_at": leg.get("observed_at"),
                    "valid_until": leg.get("valid_until"),
                    "provider": leg.get("provider"),
                }
                for leg in (cached.get("evidence") or [])[:8]
            ],
            "evidence_expires_at": cached.get("evidence_expires_at") or "",
        }
    return payload
