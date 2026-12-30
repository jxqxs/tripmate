"""行程右侧预览用的相邻景点距离/耗时。

只计算同一天内、相邻且都是普通景点（visit）的两个活动之间的路程；
车次、住宿、返程锚点不是景点，不参与距离矩阵，也会打断相邻景点配对。
"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime

from app.agents.planner.itinerary_check import (
    MODE_LABEL,
    _endpoint,
    _estimate_leg,
    _lookup_route,
    _normalize_mode,
    _now,
    _resolve_live_location,
)

_CACHE: dict[tuple, tuple[float, dict]] = {}
_LOCK = threading.Lock()
_CACHE_TTL_S = 30 * 60
_UNKNOWN_TTL_S = 2 * 60
_MAX_EDGES_PER_REQUEST = 16


def _is_lodging(act: dict) -> bool:
    explicit = str(act.get("kind") or "").strip().lower()
    if explicit in {"lodging", "hotel", "stay", "accommodation"}:
        return True
    if act.get("lodging") is True or act.get("hotel_id"):
        return True
    return any(act.get(key) not in (None, "") for key in ("check_in", "checkIn", "check_out", "checkOut"))


def _is_scenic(act: dict) -> bool:
    kind = str(act.get("kind") or "").strip().lower()
    if kind in {"train", "return", "milestone", "lodging", "hotel", "stay", "accommodation"}:
        return False
    if _is_lodging(act):
        return False
    name = f"{act.get('name') or ''} {act.get('place') or ''}"
    if any(word in name for word in ("次列车", "返程", "回程")):
        return False
    return True


def _day_value(act: dict) -> int:
    raw = act.get("day")
    if raw in (None, ""):
        return 1
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 1


def _leg_label(mode: str, mode_label: str | None) -> str:
    normalized = _normalize_mode(mode)
    return str(mode_label or MODE_LABEL.get(normalized, normalized or "步行"))


def _fallback_leg(origin: str, destination: str, mode: str, now_dt: datetime, reason: str) -> dict:
    estimated = _estimate_leg(origin, destination, mode, now_dt, reason)
    if estimated is not None:
        return estimated
    return {
        "duration_s": None,
        "distance_m": None,
        "mode": mode,
        "mode_label": MODE_LABEL.get(mode, mode),
        "provider": "unknown",
        "estimated": False,
        "reason": reason or "ROUTE_UNKNOWN",
    }


def _cached(key: tuple, compute) -> dict:
    now_ts = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and hit[0] > now_ts:
            return dict(hit[1])
    value = compute()
    ttl = _CACHE_TTL_S if (value.get("distance_m") is not None or value.get("duration_s") is not None) else _UNKNOWN_TTL_S
    with _LOCK:
        if len(_CACHE) > 512:
            _CACHE.clear()
        _CACHE[key] = (now_ts + ttl, dict(value))
    return value


def build_itinerary_legs(runtime, owner_id, trip_id, plan_record: dict) -> dict:
    """作用：为当前计划生成相邻景点的距离/耗时列表。
    输入：runtime、owner_id、trip_id、read_plan 返回记录（含 revision 和 plan）。
    输出：{"trip_id", "revision", "legs": [...]}。
    """
    plan = (plan_record or {}).get("plan") or {}
    revision = int((plan_record or {}).get("revision") or 0)
    activities = [item for item in (plan.get("activities") or []) if isinstance(item, dict) and item.get("status") != "cancelled"]
    max_day = max(1, len(plan.get("dates") or []), int(plan.get("days") or 1))
    city = str(plan.get("city") or "").strip()
    profile = str(getattr(runtime, "profile", "fixture"))
    now_dt = _now(runtime)
    key_base = f"itinerary-legs-{trip_id}-{revision}-{uuid.uuid4().hex[:6]}"
    poi_cache: dict = {}
    legs: list[dict] = []
    edges = 0

    by_day: dict[int, list[dict]] = {}
    for act in activities:
        day = _day_value(act)
        if day < 1 or day > max_day:
            continue
        by_day.setdefault(day, []).append(act)

    for day in sorted(by_day):
        rows = sorted(
            by_day[day],
            key=lambda item: (str(item.get("start") or "99:99"), str(item.get("id") or "")),
        )
        previous: dict | None = None
        for act in rows:
            if not _is_scenic(act):
                previous = None
                continue
            if previous is None:
                previous = act
                continue
            from_ep = _endpoint(previous, "exit")
            to_ep = _endpoint(act, "entry")
            mode = _normalize_mode(act.get("mode_in") or act.get("mode") or previous.get("mode_out") or "walk")
            from_loc = str(from_ep.get("location") or "")
            to_loc = str(to_ep.get("location") or "")
            if profile == "live":
                from_loc = _resolve_live_location(runtime, owner_id, from_ep, city, key_base, poi_cache) or from_loc
                to_loc = _resolve_live_location(runtime, owner_id, to_ep, city, key_base, poi_cache) or to_loc
                from_ep["location"] = from_loc
                to_ep["location"] = to_loc
            if edges >= _MAX_EDGES_PER_REQUEST:
                leg = {"duration_s": None, "distance_m": None, "mode": mode, "mode_label": MODE_LABEL.get(mode, mode), "provider": "unknown", "estimated": False, "reason": "TOO_MANY_EDGES"}
            else:
                edges += 1
                cache_key = (
                    str(trip_id),
                    revision,
                    profile,
                    city,
                    mode,
                    str(previous.get("id") or ""),
                    str(act.get("id") or ""),
                    from_loc,
                    to_loc,
                    str(from_ep.get("route_ref") or ""),
                    str(to_ep.get("route_ref") or ""),
                )

                def _compute(prev=previous, cur=act, fep=from_ep, tep=to_ep, mode_value=mode, floc=from_loc, tloc=to_loc):
                    route, reason = _lookup_route(
                        runtime,
                        owner_id,
                        trip_id,
                        fep,
                        tep,
                        0,
                        city,
                        now_dt,
                        key_base,
                        poi_cache,
                        mode_value,
                    )
                    if route is not None:
                        return route
                    if not floc or not tloc:
                        return _fallback_leg(floc, tloc, mode_value, now_dt, reason or "MISSING_LOCATION")
                    return _fallback_leg(floc, tloc, mode_value, now_dt, reason)

                leg = _cached(cache_key, _compute)
            legs.append({
                "from_id": str(previous.get("id") or ""),
                "to_id": str(act.get("id") or ""),
                "from_name": str(previous.get("name") or ""),
                "to_name": str(act.get("name") or ""),
                "day": day,
                "mode": mode,
                "mode_label": _leg_label(mode, leg.get("mode_label")),
                "distance_m": leg.get("distance_m"),
                "duration_s": leg.get("duration_s"),
                "provider": str(leg.get("provider") or ""),
                "estimated": bool(leg.get("estimated")),
                "reason": str(leg.get("reason") or ""),
            })
            previous = act
    return {"trip_id": str(trip_id), "revision": revision, "legs": legs}
