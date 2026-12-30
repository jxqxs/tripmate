"""模型主导的行程重排：增删景点后，按更新后的活动集合重新安排日期与时段。

原则：
- 固定项（已到访、锁定、预约、交通/返程锚点）保持原时间不动；
- 用户没有明确指定“第几天”时，默认智能分配到最合适的日期和时段；
- 其余活动和新加入的景点交给模型给出完整的 day/start/end 安排，
  再用真实路程耗时（高德或兜底估算）校正相邻间隔与固定锚点前后余量；
- 模型不可用或输出不合法时，用同一套路程感知排期器兜底，不因缺字段或缺少路线证据拒绝变更。
"""
from __future__ import annotations

import copy
import json
import math
import re
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Shanghai")
CLOCK_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
DAY_START = 8 * 60          # 08:00 最早开始
DAY_END = 22 * 60 + 30      # 22:30 最晚结束
DEFAULT_VISIT_MIN = 90
DEFAULT_MEAL_MIN = 60
DEFAULT_ADD_MIN = 90
DEFAULT_GAP_MIN = 20        # 没有路程数据时的保守间隔
MAX_BLOCK_MIN = 720
DEFAULT_ANCHOR_BUFFER_MIN = 15  # 与 itinerary_check.DEFAULT_ANCHOR_BUFFER_S(900s) 保持一致
KEEP_OTHERS_RE = re.compile(
    r"(别动后面|后面别动|其他别动|其它别动|不要动后面|后面不动|不要顺延|别顺延|不要改后面|后面的?都?不(?:要)?动|只加|只删|只改这一个|不要动其他|别改其他|不要调整其他)"
)
_CN_DAY = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_DAY_RE = re.compile(r"第\s*([一二两三四五六七八九十\d]{1,3})\s*[天日]")
_EN_DAY_RE = re.compile(r"\bday\s*([0-9]{1,2})\b", flags=re.IGNORECASE)


def _cn_int(token: str) -> int | None:
    text = str(token or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text in _CN_DAY:
        return _CN_DAY[text]
    if "十" in text:
        left, right = text.split("十", 1)
        return (_CN_DAY.get(left, 1) if left else 1) * 10 + (_CN_DAY.get(right, 0) if right else 0)
    return None


def extract_explicit_day(text: str, max_day: int | None = None) -> int | None:
    """识别用户是否明确指定了“第几天”；未明确指定返回 None（默认走智能分配）。"""
    raw = str(text or "")
    match = _DAY_RE.search(raw)
    day = _cn_int(match.group(1)) if match else None
    if day is None:
        found = _EN_DAY_RE.search(raw)
        if found:
            day = int(found.group(1))
    if day is None or day < 1:
        return None
    if max_day is not None and max_day >= 1:
        day = min(day, int(max_day))
    return day


def _clock_minutes(value) -> int | None:
    text = str(value or "").strip()
    if not CLOCK_RE.fullmatch(text):
        return None
    return int(text[:2]) * 60 + int(text[3:])


def _format(minutes: int) -> str:
    minutes = max(0, min(24 * 60 - 1, int(minutes)))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _activity_kind(act: dict) -> str:
    explicit = str(act.get("kind") or "").strip().lower()
    if explicit in {"visit", "train", "milestone", "return"}:
        return explicit
    if explicit in {"lodging", "hotel", "stay", "accommodation"}:
        return "milestone"
    name = str(act.get("name") or "")
    place = str(act.get("place") or "")
    text = f"{name} {place}"
    if re.search(r"(返程|回程|最晚到站)", text):
        return "return"
    if re.search(r"(列车|高铁|动车|火车|车次|[GDCZTKLSY]\d{1,4})", text):
        return "train"
    return "visit"


def _is_lodging(act: dict) -> bool:
    explicit = str(act.get("kind") or "").strip().lower()
    if explicit in {"lodging", "hotel", "stay", "accommodation"}:
        return True
    if act.get("lodging") is True or act.get("hotel_id"):
        return True
    return any(act.get(key) not in (None, "") for key in ("check_in", "checkIn", "check_out", "checkOut"))


def _is_scenic(act: dict) -> bool:
    """只有普通游览/餐饮等可移动景点参与坐标补齐和两两通行耗时矩阵。"""
    return _activity_kind(act) == "visit" and not _is_lodging(act)


def _is_fixed(act: dict) -> bool:
    if str(act.get("status") or "") == "visited":
        return True
    if _is_lodging(act):
        return True
    kind = _activity_kind(act)
    if kind in {"return", "train"}:
        return True
    return bool(act.get("locked") or act.get("reservation"))


def _in_trip_day(act: dict, max_day: int) -> bool:
    raw = act.get("day")
    if raw in (None, ""):
        return True
    try:
        day = int(raw)
    except (TypeError, ValueError):
        return True
    return 1 <= day <= max_day


def _default_duration(act: dict) -> int:
    for field in ("duration_min", "duration_minutes"):
        raw = act.get(field)
        if raw is not None:
            try:
                value = int(raw)
                if value > 0:
                    return min(MAX_BLOCK_MIN, value)
            except (TypeError, ValueError):
                pass
    start = _clock_minutes(act.get("start"))
    end = _clock_minutes(act.get("end"))
    if start is not None and end is not None and end > start:
        return min(MAX_BLOCK_MIN, max(15, end - start))
    name = str(act.get("name") or "")
    if re.search(r"(早餐|午餐|晚餐|吃饭|午饭|晚饭|美食|餐厅)", name):
        return DEFAULT_MEAL_MIN
    if _activity_kind(act) in {"milestone", "return", "train"}:
        return 30
    return DEFAULT_VISIT_MIN


def _buffer_min(act: dict) -> int:
    """到达占本站前的预留缓冲（分钟），与 itinerary_check._build_stop 口径一致。"""
    raw = act.get("buffer_s")
    if raw is not None:
        try:
            return max(0, int(raw)) // 60
        except (TypeError, ValueError):
            return 0
    raw_min = act.get("buffer_min")
    if raw_min is not None:
        try:
            return max(0, int(raw_min))
        except (TypeError, ValueError):
            return 0
    kind = _activity_kind(act)
    if kind in {"return", "train"} or act.get("locked") or act.get("reservation"):
        return DEFAULT_ANCHOR_BUFFER_MIN
    return 0


def _day_count(plan: dict, activities: list[dict]) -> int:
    max_act_day = max(
        [int(item.get("day") or 1) for item in activities if isinstance(item, dict) and str(item.get("day") or "").isdigit() and int(item.get("day") or 1) > 0] or [1]
    )
    return max(1, len(plan.get("dates") or []), int(plan.get("days") or 1), max_act_day)


def _by_id(activities: list[dict], act_id: str) -> dict:
    for act in activities:
        if str(act.get("id") or "") == act_id:
            return act
    return {}


def _prepare_adds(adds: list[dict]) -> list[dict]:
    prepared: list[dict] = []
    for item in adds or []:
        if not isinstance(item, dict):
            continue
        row = copy.deepcopy(item)
        if not row.get("id"):
            row["id"] = f"new-{uuid.uuid4().hex[:8]}"
        name = str(row.get("name") or "").strip()
        row.setdefault("place", name)
        row.setdefault("kind", "visit")
        row.setdefault("status", "planned")
        row.setdefault("locked", False)
        row.setdefault("reservation", False)
        start_min = _clock_minutes(row.get("start"))
        end_min = _clock_minutes(row.get("end"))
        duration = _default_duration(row)
        if start_min is None:
            start_min = 10 * 60
            row["start"] = _format(start_min)
        if end_min is None or end_min <= start_min:
            end_min = start_min + duration
            row["end"] = _format(end_min)
        row.setdefault("duration_min", max(1, end_min - start_min))
        prepared.append(row)
    return prepared


# ---------------------------------------------------------------------------
# 路程耗时（复用 itinerary_check 的路线网关与兜底估算）
# ---------------------------------------------------------------------------

_DEFAULT_TRAVEL_MIN = {"walk": 15, "drive": 12, "transit": 20, "bike": 10}


def _normalize_mode(value) -> str:
    raw = str(value or "walk").strip().lower()
    mapping = {
        "walking": "walk", "foot": "walk", "步行": "walk", "走路": "walk",
        "driving": "drive", "car": "drive", "taxi": "drive", "驾车": "drive", "开车": "drive", "打车": "drive", "出租": "drive",
        "public": "transit", "bus": "transit", "metro": "transit", "subway": "transit", "公交": "transit", "地铁": "transit", "公共交通": "transit",
        "bicycle": "bike", "bicycling": "bike", "cycling": "bike", "骑行": "bike", "单车": "bike",
    }
    return mapping.get(raw, raw or "walk")


class _TravelContext:
    def __init__(self, runtime, owner_id, trip_id, plan_city: str, key: str):
        self.runtime = runtime
        self.owner_id = owner_id
        self.trip_id = trip_id
        self.plan_city = plan_city
        self.key = key or uuid.uuid4().hex[:8]
        self.cache: dict[tuple[str, str, str], int] = {}
        self.poi_cache: dict = {}
        self.now_dt = None
        self.lookups = 0

    def minutes(self, from_act: dict, to_act: dict) -> int:
        if not from_act or not to_act:
            return 0
        mode = _normalize_mode(to_act.get("mode_in") or to_act.get("mode") or "walk")
        try:
            from app.agents.planner import itinerary_check as check

            from_ep = check._endpoint(from_act, "exit")
            to_ep = check._endpoint(to_act, "entry")
        except Exception:
            from_ep = {"point": str(from_act.get("id") or from_act.get("name") or ""), "route_ref": "", "location": "", "name": str(from_act.get("name") or "")}
            to_ep = {"point": str(to_act.get("id") or to_act.get("name") or ""), "route_ref": "", "location": "", "name": str(to_act.get("name") or "")}
        if from_ep.get("point") and from_ep.get("point") == to_ep.get("point"):
            return 0
        cache_key = (str(from_ep.get("point") or ""), str(to_ep.get("point") or ""), mode)
        if cache_key in self.cache:
            return self.cache[cache_key]
        minutes = None
        if self.lookups < 60:
            self.lookups += 1
            try:
                from app.agents.planner import itinerary_check as check

                if self.now_dt is None:
                    self.now_dt = check._now(self.runtime)
                bucket = 12
                leg, _fail = check._lookup_route(
                    self.runtime,
                    self.owner_id,
                    self.trip_id,
                    from_ep,
                    to_ep,
                    bucket,
                    self.plan_city,
                    self.now_dt,
                    f"{self.key}-leg-{self.lookups}",
                    self.poi_cache,
                    mode,
                )
                if leg and int(leg.get("duration_s") or 0) > 0:
                    minutes = max(1, int(math.ceil(int(leg["duration_s"]) / 60.0)))
            except Exception:
                minutes = None
        if minutes is None:
            minutes = _DEFAULT_TRAVEL_MIN.get(mode, DEFAULT_GAP_MIN)
        self.cache[cache_key] = minutes
        return minutes

    def known_minutes(self, from_act: dict, to_act: dict) -> int | None:
        """只返回高德/路线替身真实查询到的通行分钟；未知返回 None（不用默认值伪装）。"""
        if not from_act or not to_act:
            return 0
        mode = _normalize_mode(to_act.get("mode_in") or to_act.get("mode") or "walk")
        try:
            from app.agents.planner import itinerary_check as check

            from_ep = check._endpoint(from_act, "exit")
            to_ep = check._endpoint(to_act, "entry")
        except Exception:
            return None
        if from_ep.get("point") and from_ep.get("point") == to_ep.get("point"):
            return 0
        if self.lookups >= 60:
            return None
        self.lookups += 1
        try:
            from app.agents.planner import itinerary_check as check

            if self.now_dt is None:
                self.now_dt = check._now(self.runtime)
            leg, _fail = check._lookup_route(
                self.runtime,
                self.owner_id,
                self.trip_id,
                from_ep,
                to_ep,
                12,
                self.plan_city,
                self.now_dt,
                f"{self.key}-known-{self.lookups}",
                self.poi_cache,
                mode,
            )
            if leg and int(leg.get("duration_s") or 0) > 0:
                return max(1, int(math.ceil(int(leg["duration_s"]) / 60.0)))
        except Exception:
            return None
        return None


def _resolve_activity_coords(runtime, owner_id, act: dict, plan_city: str, key: str, poi_cache: dict) -> str:
    """为景点活动补齐经纬度坐标（优先已有坐标，其次用高德 POI 查询）；交通/住宿/锚点不参与。"""
    if not _is_scenic(act):
        return ""
    try:
        from app.agents.planner import itinerary_check as check

        location = check._coords_text(act.get("location")) or check._coords_text(act.get("lnglat")) or check._coords_text(act.get("coords"))
    except Exception:
        location = ""
    if location:
        act["location"] = location
        return location
    if getattr(runtime, "profile", "fixture") != "live":
        return ""
    try:
        from app.agents.planner import itinerary_check as check

        endpoint = check._endpoint(act, "entry")
        resolved = check._resolve_live_location(runtime, owner_id, endpoint, plan_city, key, poi_cache)
    except Exception:
        resolved = ""
    if resolved:
        act["location"] = resolved
    return resolved


def _travel_minutes_from_coords(a_loc: str, b_loc: str, mode: str) -> int | None:
    """用坐标估算两点通行分钟数（直线距离×绕行系数/速度）；缺坐标返回 None。"""
    try:
        from app.agents.planner import itinerary_check as check

        if not a_loc or not b_loc:
            return None
        estimate = check._estimate_leg(a_loc, b_loc, mode or "walk", datetime.now(ZONE))
        if estimate and int(estimate.get("duration_s") or 0) > 0:
            return max(1, int(math.ceil(int(estimate["duration_s"]) / 60.0)))
        default = check._default_estimate_leg(mode or "walk", datetime.now(ZONE))
        if default and int(default.get("duration_s") or 0) > 0:
            return max(1, int(math.ceil(int(default["duration_s"]) / 60.0)))
    except Exception:
        return None
    return None


def _build_travel_matrix(
    runtime,
    owner_id,
    trip_id,
    plan: dict,
    activities: list[dict],
    add_ids: set[str],
    key: str,
) -> tuple[dict[tuple[str, str], int], dict[str, str], int]:
    """构建用于模型排序的真实通行耗时矩阵。

    先为活动补齐坐标；优先用高德路线接口查询（涉及新增景点和固定锚点的组合优先，
    最多调用 16 次避免耗时过长），其余有坐标的组合用坐标距离估算兜底。
    返回 (matrix[(a,b)]=分钟, coords{id: "lng,lat"}, route_calls)。
    """
    matrix: dict[tuple[str, str], int] = {}
    coords: dict[str, str] = {}
    if not activities:
        return matrix, coords, 0
    city = str(plan.get("city") or "").strip()
    poi_cache: dict = {}
    scenic_acts = [act for act in activities if _is_scenic(act)]
    for act in scenic_acts:
        aid = str(act.get("id") or "")
        if not aid:
            continue
        location = _resolve_activity_coords(runtime, owner_id, act, city, key, poi_cache)
        if location:
            coords[aid] = location

    profile = str(getattr(runtime, "profile", "fixture"))
    travel_ctx = _TravelContext(runtime, owner_id, trip_id, city, key)
    # 只计算景点之间的两两通行耗时；车次、住宿、返程锚点不进入矩阵。
    priority_ids = {str(act.get("id") or "") for act in scenic_acts if str(act.get("id") or "") in add_ids}
    pairs: list[tuple[dict, dict, bool]] = []
    for i, first in enumerate(scenic_acts):
        for second in scenic_acts[i + 1 :]:
            aid, bid = str(first.get("id") or ""), str(second.get("id") or "")
            if not aid or not bid:
                continue
            high = aid in priority_ids or bid in priority_ids
            pairs.append((first, second, high))
    pairs.sort(key=lambda item: (0 if item[2] else 1,))
    max_route_calls = 16 if profile == "live" else 60
    route_calls = 0
    for first, second, high in pairs:
        aid, bid = str(first.get("id") or ""), str(second.get("id") or "")
        minutes: int | None = None
        # fixture 全部走查询替身；live 只对高优先级组合走高德路线，其余用坐标估算兜底。
        if route_calls < max_route_calls and (profile != "live" or high or not (coords.get(aid) and coords.get(bid))):
            route_calls += 1
            minutes = travel_ctx.known_minutes(first, second)
        mode = _normalize_mode(second.get("mode_in") or second.get("mode") or "walk")
        if minutes is None and coords.get(aid) and coords.get(bid):
            minutes = _travel_minutes_from_coords(coords[aid], coords[bid], mode)
        if minutes is None:
            continue  # 未知路程不写入矩阵，避免用默认值误导排序
        matrix[(aid, bid)] = max(1, int(minutes))
        matrix[(bid, aid)] = max(1, int(minutes))
    return matrix, coords, route_calls


# ---------------------------------------------------------------------------
# 路程感知排期器
# ---------------------------------------------------------------------------

def _segment_window(prev_anchor: dict | None, next_anchor: dict | None, first_item: dict | None, last_item: dict | None, ctx: _TravelContext) -> tuple[int, int]:
    if prev_anchor is None:
        lower = DAY_START
    else:
        lower = _anchor_end(prev_anchor) + (ctx.minutes(prev_anchor, first_item) if first_item else 0) + ( _buffer_min(first_item) if first_item else 0)
    if next_anchor is None:
        upper = DAY_END
    else:
        travel = ctx.minutes(last_item, next_anchor) if last_item else 0
        upper = _anchor_start(next_anchor) - travel - _buffer_min(next_anchor)
    return lower, upper


def _anchor_start(act: dict) -> int:
    parsed = _clock_minutes(act.get("start"))
    if parsed is not None:
        return parsed
    return DAY_START


def _anchor_end(act: dict) -> int:
    start = _anchor_start(act)
    end = _clock_minutes(act.get("end"))
    if end is not None and end >= start:
        return end
    return start + (30 if _activity_kind(act) in {"milestone", "return", "train"} else _default_duration(act))


def _schedule_segment(items: list[str], acts_by_id: dict[str, dict], desired: dict[str, int], ctx: _TravelContext, prev_anchor: dict | None, next_anchor: dict | None, *, tight: bool) -> tuple[dict[str, tuple[int, int]], list[str]]:
    placements: dict[str, tuple[int, int]] = {}
    prev_act = prev_anchor
    prev_end = _anchor_end(prev_anchor) if prev_anchor else None
    for idx, act_id in enumerate(items):
        act = acts_by_id.get(act_id) or {}
        duration = _default_duration(act)
        if prev_act is None:
            earliest = DAY_START
        else:
            earliest = (prev_end if prev_end is not None else _anchor_end(prev_act)) + ctx.minutes(prev_act, act) + _buffer_min(act)
        start = earliest if tight else max(earliest, int(desired.get(act_id) or earliest))
        # 若用户/模型给的期望时间早于可行窗口，自动顺延到最早可行时间。
        end = start + duration
        limit = DAY_END
        if idx == len(items) - 1 and next_anchor is not None:
            limit = min(limit, _anchor_start(next_anchor) - ctx.minutes(act, next_anchor) - _buffer_min(next_anchor))
        if start < DAY_START or end > limit:
            return placements, list(items[idx:])
        placements[act_id] = (start, end)
        prev_act = act
        prev_end = end
    return placements, []


def _schedule_day(day: int, order: list[str], acts_by_id: dict[str, dict], desired: dict[str, int], fixed_ids: set[str], ctx: _TravelContext) -> tuple[dict[str, tuple[int, int]], list[str]]:
    """安排单日：固定锚点时间不动，其余活动按顺序塞入锚点之间的窗口。"""
    placements: dict[str, tuple[int, int]] = {}
    overflow: list[str] = []
    # 固定锚点放入固定时间；非固定按 order 中与锚点的相对顺序分段。
    anchors = [act_id for act_id in order if act_id in fixed_ids]
    for anchor_id in anchors:
        act = acts_by_id.get(anchor_id) or {}
        placements[anchor_id] = (_anchor_start(act), _anchor_end(act))
    # 按顺序切段
    segments: list[tuple[dict | None, dict | None, list[str]]] = []
    prev_anchor: dict | None = None
    current: list[str] = []
    for act_id in order:
        if act_id in fixed_ids:
            segments.append((prev_anchor, acts_by_id.get(act_id) or {}, current))
            prev_anchor = acts_by_id.get(act_id) or {}
            current = []
        else:
            current.append(act_id)
    segments.append((prev_anchor, None, current))
    for prev_a, next_a, items in segments:
        if not items:
            continue
        # 先去重相邻重复（理论上不会出现）
        first_item = acts_by_id.get(items[0]) or {}
        last_item = acts_by_id.get(items[-1]) or {}
        if prev_a is not None and next_a is not None and _anchor_end(prev_a) > _anchor_start(next_a):
            # 锚点顺序本身矛盾，交给溢出处理。
            overflow.extend(items)
            continue
        placed, spill = _schedule_segment(items, acts_by_id, desired, ctx, prev_a, next_a, tight=False)
        if not spill:
            placements.update(placed)
            continue
        # 期望时间排不下时，尝试从窗口最早时刻紧凑排；仍放不下才溢出。
        placed_tight, spill_tight = _schedule_segment(items, acts_by_id, desired, ctx, prev_a, next_a, tight=True)
        placements.update(placed_tight)
        overflow.extend(spill_tight)
    return placements, overflow


def _day_load(order: list[str], acts_by_id: dict[str, dict]) -> int:
    total = 0
    for act_id in order:
        act = acts_by_id.get(act_id) or {}
        total += _default_duration(act)
    return total


def _schedule_orders(
    runtime,
    owner_id,
    trip_id,
    plan: dict,
    activities: list[dict],
    orders: dict[int, list[str]],
    desired: dict[str, int],
    fixed_ids: set[str],
    pinned_ids: set[str],
    pinned_day: int | None,
    max_day: int,
    key: str,
) -> dict[str, dict] | None:
    acts_by_id = {str(act.get("id") or ""): act for act in activities}
    ctx = _TravelContext(runtime, owner_id, trip_id, str(plan.get("city") or "").strip(), key)
    times: dict[str, dict] = {}
    overflow: list[str] = []
    day_of: dict[str, int] = {}
    clean_orders: dict[int, list[str]] = {day: [] for day in range(1, max_day + 1)}
    # 过滤掉不属于当前天的活动
    for day in range(1, max_day + 1):
        for act_id in orders.get(day) or []:
            if act_id in acts_by_id and act_id not in day_of:
                clean_orders[day].append(act_id)
                day_of[act_id] = day
    for act in activities:
        act_id = str(act.get("id") or "")
        if act_id and act_id not in day_of:
            day = max(1, min(max_day, int(act.get("day") or 1)))
            clean_orders[day].append(act_id)
            day_of[act_id] = day
    orders = clean_orders

    for day in range(1, max_day + 1):
        placements, spill = _schedule_day(day, orders[day], acts_by_id, desired, fixed_ids, ctx)
        for act_id, (start, end) in placements.items():
            times[act_id] = {"day": day, "start": _format(start), "end": _format(end)}
        overflow.extend(spill)

    # 溢出活动在用户允许的日期范围内重新分配（默认智能分配时允许跨天）。
    guard = 0
    while overflow and guard < 40:
        guard += 1
        act_id = overflow.pop(0)
        if act_id not in acts_by_id:
            continue
        origin_day = day_of.get(act_id) or 1
        is_pinned = act_id in pinned_ids and pinned_day is not None
        if is_pinned and origin_day == pinned_day:
            return None  # 用户明确指定了第几天，但当天确实排不下
        candidates = [d for d in range(1, max_day + 1) if d != origin_day]
        if is_pinned:
            candidates = [d for d in candidates if d == pinned_day]
        placed = False
        # 优先放到当前负载最轻的日期。
        for target_day in sorted(candidates, key=lambda d: (_day_load(orders[d], acts_by_id), d)):
            base_order = orders[target_day]
            last_return_idx = len(base_order)
            for idx, other_id in enumerate(base_order):
                other = acts_by_id.get(other_id) or {}
                if other_id in fixed_ids and _activity_kind(other) in {"return", "train"}:
                    last_return_idx = idx
            best: tuple[list[str], dict[str, tuple[int, int]]] | None = None
            for insert_idx in range(0, last_return_idx + 1):
                trial_order = base_order[:insert_idx] + [act_id] + base_order[insert_idx:]
                placements, spill = _schedule_day(target_day, trial_order, acts_by_id, desired, fixed_ids, ctx)
                if spill:
                    continue
                # 被移动活动本身不能安排在固定返程之后
                got = placements.get(act_id)
                if got is None:
                    continue
                if any(
                    other_id in fixed_ids and _activity_kind(acts_by_id.get(other_id) or {}) in {"return", "train"}
                    and got[1] > _anchor_start(acts_by_id.get(other_id) or {})
                    for other_id in trial_order
                ):
                    continue
                best = (trial_order, placements)
                break
            if best is not None:
                trial_order, placements = best
                day_of[act_id] = target_day
                orders[target_day] = trial_order
                try:
                    orders[origin_day].remove(act_id)
                except ValueError:
                    pass
                times.pop(act_id, None)
                for placed_id, (start, end) in placements.items():
                    times[placed_id] = {"day": target_day, "start": _format(start), "end": _format(end)}
                # 原日期被移除活动后时间仍可行（空隙变大），保留原排期。
                placed = True
                break
        if not placed:
            return None
    if overflow:
        return None
    # 校验所有活动都有时间
    if any(str(act.get("id") or "") not in times for act in activities):
        return None
    return times


# ---------------------------------------------------------------------------
# 模型输出解析与兜底分配
# ---------------------------------------------------------------------------

def _parse_json(text: str) -> dict | None:
    raw = (text or "").strip()
    if not raw:
        return None
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?", "", raw).strip().rstrip("`").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        raw = raw[start : end + 1]
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(body, list):
        return {"activities": body}
    return body if isinstance(body, dict) else None


async def _call_replan_model(runtime, owner_id, key: str, lines: list[str]) -> dict | None:
    injected = getattr(runtime, "replan_model", None)
    if callable(injected):
        try:
            result = injected("\n".join(lines))
            if hasattr(result, "__await__"):
                result = await result
            if isinstance(result, dict):
                return result
            return _parse_json(str(result or ""))
        except Exception:
            return None
    if getattr(runtime, "profile", "fixture") != "live":
        return None
    try:
        from app.ai.gateway import execute

        result = await execute(
            runtime,
            owner_id,
            {
                "task": "planning",
                "operation": "plan",
                "operation_id": f"replan-{uuid.uuid4().hex}",
                "text": "重排行程",
                "system": "\n".join(lines),
                "allowed_ids": [],
                "root_run_id": uuid.uuid4(),
                "max_tokens": 900,
            },
        )
    except Exception:
        return None
    if result.get("status") != "ok" or not result.get("output"):
        return None
    return _parse_json(str((result.get("output") or {}).get("text") or ""))


def _model_orders(
    raw: dict | None,
    activities: list[dict],
    max_day: int,
    pinned_ids: set[str],
    pinned_day: int | None,
) -> tuple[dict[int, list[str]], dict[str, int]] | None:
    """解析模型给出的完整安排；只要求覆盖全部活动、日期合法、固定项不乱动。"""
    if not isinstance(raw, dict):
        return None
    rows = raw.get("activities") if isinstance(raw.get("activities"), list) else raw
    if not isinstance(rows, list) or not rows:
        return None
    by_id = {str(act.get("id") or ""): act for act in activities}
    by_name = {str(act.get("name") or "").strip(): str(act.get("id") or "") for act in activities if str(act.get("name") or "").strip()}
    parsed: dict[str, dict] = {}
    ordered_rows: list[tuple[int, int, str]] = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            return None
        act_id = str(row.get("id") or "").strip()
        if not act_id:
            act_id = by_name.get(str(row.get("name") or "").strip(), "")
        if not act_id or act_id not in by_id or act_id in parsed:
            return None
        try:
            day = int(row.get("day"))
        except (TypeError, ValueError):
            return None
        if day < 1 or day > max_day:
            return None
        start = _clock_minutes(row.get("start"))
        end = _clock_minutes(row.get("end"))
        if start is None or end is None:
            return None
        act = by_id[act_id]
        if _is_fixed(act):
            orig_day = int(act.get("day") or 1)
            orig_start = _clock_minutes(act.get("start"))
            orig_end = _clock_minutes(act.get("end"))
            if day != orig_day:
                return None
            if orig_start is not None:
                start = orig_start
            if orig_end is not None and orig_end >= (orig_start or 0):
                end = orig_end
            elif end < start:
                end = start
        if end < start:
            return None
        if act_id in pinned_ids and pinned_day is not None and day != pinned_day:
            return None
        parsed[act_id] = {"day": day, "start": start, "end": end}
        ordered_rows.append((day, start, act_id))
    if set(parsed) != set(by_id):
        return None
    orders: dict[int, list[str]] = {day: [] for day in range(1, max_day + 1)}
    ordered_rows.sort(key=lambda item: (item[0], item[1]))
    for day, _start, act_id in ordered_rows:
        orders[day].append(act_id)
    desired = {act_id: int(data["start"]) for act_id, data in parsed.items()}
    return orders, desired


def _fallback_orders(
    activities: list[dict],
    add_ids: set[str],
    pinned_ids: set[str],
    pinned_day: int | None,
    max_day: int,
    explicit_day_map: dict[str, int] | None = None,
    matrix: dict[tuple[str, str], int] | None = None,
) -> tuple[dict[int, list[str]], dict[str, int]]:
    """确定性兜底分配：固定锚点不动；新景点按实际通行耗时和当天负载选最合适的日期，
    每天内部用最近邻顺序按直角/通行耗时顺路排序（模型不可用时的真实路线兜底）。
    """
    by_id = {str(act.get("id") or ""): act for act in activities}
    orders: dict[int, list[str]] = {day: [] for day in range(1, max_day + 1)}
    desired: dict[str, int] = {}
    loads: dict[int, int] = {day: 0 for day in range(1, max_day + 1)}
    original_day: dict[str, int] = {}
    for act in activities:
        act_id = str(act.get("id") or "")
        day = max(1, min(max_day, int(act.get("day") or 1) if str(act.get("day") or "").isdigit() else 1))
        original_day[act_id] = day
        start = _clock_minutes(act.get("start"))
        desired[act_id] = start if start is not None else (DAY_START if act_id in add_ids else DAY_START + 90)

    def known(a_id: str, b_id: str) -> int | None:
        if a_id == b_id:
            return 0
        if matrix and (a_id, b_id) in matrix:
            return int(matrix[(a_id, b_id)])
        return None

    def travel(a_id: str, b_id: str) -> int:
        value = known(a_id, b_id)
        return value if value is not None else DEFAULT_GAP_MIN

    # 1) 原有活动保留原日期；固定锚点优先确定。
    members: dict[int, list[dict]] = {day: [] for day in range(1, max_day + 1)}
    for act in activities:
        act_id = str(act.get("id") or "")
        if act_id in add_ids:
            continue
        day = original_day.get(act_id, 1)
        members[day].append(act)
        loads[day] = loads.get(day, 0) + _default_duration(act)

    # 2) 新景点：明确指定日期/固定优先放指定天；否则按"与当天活动的最近通行时间 + 当天总时长"评分选最优日期。
    for act in activities:
        act_id = str(act.get("id") or "")
        if act_id not in add_ids:
            continue
        duration = _default_duration(act)
        preferred_day = max(1, min(max_day, int(act.get("day") or 1) if str(act.get("day") or "").isdigit() else 1))
        forced = (act_id in pinned_ids and pinned_day is not None) or (explicit_day_map and act_id in explicit_day_map)
        if forced:
            target_day = pinned_day if (act_id in pinned_ids and pinned_day is not None) else max(1, min(max_day, int((explicit_day_map or {}).get(act_id) or preferred_day)))
        else:
            best_day = 1
            best_score = None
            for day in range(1, max_day + 1):
                day_acts = members.get(day) or []
                nearest_known = [
                    value
                    for other in day_acts
                    for value in [known(act_id, str(other.get("id") or ""))]
                    if value is not None
                ]
                if nearest_known:
                    nearest = min(nearest_known)
                elif day_acts:
                    nearest = DEFAULT_GAP_MIN + 10
                else:
                    nearest = DEFAULT_GAP_MIN + 20
                load_penalty = 0.08 * loads.get(day, 0) + (180 if loads.get(day, 0) + duration > 600 else 0)
                preference = 0 if day == preferred_day else 6
                score = nearest + load_penalty + preference
                if best_score is None or score < best_score:
                    best_score, best_day = score, day
            target_day = best_day
        members[target_day].append(act)
        loads[target_day] = loads.get(target_day, 0) + duration

    # 3) 每天内部：固定锚点按时间切开若干段；每段内按最近邻重排可移动活动，顺路为先。
    fixed_ids = {str(act.get("id") or "") for act in activities if _is_fixed(act)}
    for day in range(1, max_day + 1):
        day_acts = members.get(day) or []
        anchors = sorted([act for act in day_acts if str(act.get("id") or "") in fixed_ids], key=lambda act: (_anchor_start(act), str(act.get("id") or "")))
        movables = [act for act in day_acts if str(act.get("id") or "") not in fixed_ids]
        # 将 movable 按期望日期/时间分配到固定锚点之间的段（未固定按原始相对顺序尽量保持同日）。
        anchor_ids = [str(act.get("id") or "") for act in anchors]
        # 先按原有顺序（原始开始时间）分到最近的前后锚点段
        buckets: list[list[dict]] = [[] for _ in range(len(anchors) + 1)]
        for act in movables:
            aid = str(act.get("id") or "")
            start_ref = _anchor_start(act)
            slot = 0
            for idx, anchor in enumerate(anchors):
                anchor_start = _anchor_start(anchor)
                if aid in add_ids:
                    # 新景点：放在与它最接近的锚点之后/之前；暂无依据时按当天负载放在末尾段
                    continue
                if start_ref >= anchor_start:
                    slot = idx + 1
            buckets[slot].append(act)
        # 新景点插入到与其通行耗时最小的锚点所在段（没有锚点时全部放首段）
        for act in movables:
            aid = str(act.get("id") or "")
            if aid not in add_ids:
                continue
            if anchor_ids:
                best_idx = 0
                best_cost = None
                for slot in range(len(anchors) + 1):
                    prev_a = anchors[slot - 1] if slot > 0 else None
                    next_a = anchors[slot] if slot < len(anchors) else None
                    cost = 0
                    if prev_a is not None:
                        cost += travel(str(prev_a.get("id") or ""), aid)
                    if next_a is not None:
                        cost += travel(aid, str(next_a.get("id") or ""))
                    if best_cost is None or cost < best_cost:
                        best_cost, best_idx = cost, slot
                buckets[best_idx].append(act)
            else:
                buckets[0].append(act)
        # 每段内最近邻排序：从上一锚点出发（无锚点时从期望开始最早的/首项开始）
        ordered: list[str] = []
        for slot, items in enumerate(buckets):
            if not items:
                if slot < len(anchors):
                    ordered.append(anchor_ids[slot])
                continue
            prev_id = anchor_ids[slot - 1] if slot > 0 else None
            remaining = list(items)
            if prev_id is None:
                remaining.sort(key=lambda act: (desired.get(str(act.get("id") or ""), DAY_START + 90), str(act.get("id") or "")))
                current = remaining.pop(0)
            else:
                prev_value = known(prev_id, str(remaining[0].get("id") or ""))
                current = min(
                    remaining,
                    key=lambda act: (
                        known(prev_id, str(act.get("id") or "")) if known(prev_id, str(act.get("id") or "")) is not None else 9999,
                        desired.get(str(act.get("id") or ""), DAY_START + 90),
                        str(act.get("id") or ""),
                    ),
                )
                remaining.remove(current)
            ordered.append(str(current.get("id") or ""))
            while remaining:
                cur_id = ordered[-1]
                nxt = min(
                    remaining,
                    key=lambda act: (
                        known(cur_id, str(act.get("id") or "")) if known(cur_id, str(act.get("id") or "")) is not None else 9999,
                        desired.get(str(act.get("id") or ""), DAY_START + 90),
                        str(act.get("id") or ""),
                    ),
                )
                remaining.remove(nxt)
                ordered.append(str(nxt.get("id") or ""))
            if slot < len(anchors):
                ordered.append(anchor_ids[slot])
        # 兜底：加入遗漏项
        for act in day_acts:
            aid = str(act.get("id") or "")
            if aid and aid not in ordered:
                ordered.append(aid)
        orders[day] = ordered
        # 保留各活动的建议开始时间（新增景点由 _prepare_adds 提供的时间或 10:00 兜底），
        # 实际排期时若前序活动导致冲突会自动顺延到最早可行时刻。
    return orders, desired


def _best_effort_times(plan: dict, activities: list[dict], add_ids: set[str]) -> dict[str, dict]:
    """排期器也失败时的保底时间表，保证调用方仍有候选可展示（可能提示冲突）。"""
    max_day = _day_count(plan, activities)
    orders, desired = _fallback_orders(activities, add_ids, set(), None, max_day)
    times: dict[str, dict] = {}
    by_id = {str(act.get("id") or ""): act for act in activities}
    for day, order in orders.items():
        cursor = DAY_START
        for act_id in order:
            act = by_id.get(act_id) or {}
            duration = _default_duration(act)
            start = _clock_minutes(act.get("start")) if _is_fixed(act) else None
            if start is None:
                start = max(cursor, int(desired.get(act_id) or DAY_START))
            start = min(start, max(DAY_START, DAY_END - duration))
            end = start + duration
            times[act_id] = {"day": day, "start": _format(start), "end": _format(end)}
            cursor = end + DEFAULT_GAP_MIN
    return times


def _prompt_lines(
    plan: dict,
    activities: list[dict],
    add_ids: set[str],
    hint: str,
    pinned_day: int | None,
    matrix: dict[tuple[str, str], int] | None = None,
    coords: dict[str, str] | None = None,
) -> list[str]:
    city = str(plan.get("city") or "")
    dates = [str(item) for item in (plan.get("dates") or []) if item]
    coords = coords or {}
    rows = []
    for act in activities:
        aid = str(act.get("id") or "")
        rows.append(
            {
                "id": aid,
                "name": str(act.get("name") or ""),
                "place": str(act.get("place") or ""),
                "day": act.get("day"),
                "start": act.get("start"),
                "end": act.get("end"),
                "duration_min": _default_duration(act),
                "fixed": _is_fixed(act),
                "is_new": aid in add_ids,
                "kind": _activity_kind(act),
                "date": str(act.get("date") or act.get("depart_date") or ""),
                "address": str(act.get("address") or ""),
                "coords": coords.get(aid, ""),
            }
        )
    lines = [
        f"城市：{city or '目的地'}；日期：{dates or '未定'}；共 {max(1, len(dates), int(plan.get('days') or 1))} 天。",
    ]
    if hint:
        lines.append(f"用户原话：{hint}")
    if pinned_day is not None:
        lines.append(f"用户明确要求新增景点安排在第{pinned_day}天；is_new=true 的活动必须放在第{pinned_day}天。")
    else:
        lines.append(
            "用户没有指定第几天：请根据各景点的地理位置、每天现有行程的松紧和开放时段，"
            "把所有 is_new=true 的新景点智能分配到最合适的日期，并同步调整非固定活动的先后和时段；"
            "不要询问用户第几天，也不要把新景点全部堆在同一天。"
        )
    lines.append("当前需要重新安排的活动集合（fixed=true 的活动时间绝对不能改）：")
    lines.append(json.dumps(rows, ensure_ascii=False))
    if matrix:
        # 只输出单向唯一对，避免提示词过长；分钟数来自高德路线或坐标估算。
        # 仅包含景点（visit）活动，交通/住宿/锚点不进入景点距离矩阵。
        ids = [str(act.get("id") or "") for act in activities if _is_scenic(act)]
        pairs = {}
        for i, aid in enumerate(ids):
            for bid in ids[i + 1 :]:
                if (aid, bid) in matrix:
                    pairs[f"{aid}->{bid}"] = int(matrix[(aid, bid)])
        if pairs:
            lines.append("两两通行耗时矩阵（分钟，步行/默认方式；请据此把顺路的景点放在相邻位置，跨天分配也要考虑距离）：")
            lines.append(json.dumps(pairs, ensure_ascii=False))
    lines.append(
        "请为所有活动（包括 is_new=true 的新景点）安排合理的 day/start/end："
        "每天 08:00 到 22:30 之间；相邻活动的开始间隔必须不小于上一条到这一条的通行耗时加 10 分钟缓冲；"
        "固定返程/交通锚点前要留足路程和缓冲；根据上面的坐标和两两通行耗时把地理位置相近的景点放在同一天并相邻排序，"
        "不要把新景点全部堆在一天，也不要打乱固定锚点；不要删除或遗漏任何活动。"
        '只输出 JSON：{"activities":[{"id":"...","day":1,"start":"09:00","end":"10:30"}]}'
    )
    return lines


def _collection(plan: dict, activities: list[dict] | None, adds: list[dict], remove_ids: list[str] | None) -> tuple[list[dict], set[str]]:
    base = [copy.deepcopy(item) for item in (activities if activities is not None else (plan.get("activities") or [])) if isinstance(item, dict)]
    remove_set = {str(item) for item in (remove_ids or []) if str(item)}
    kept = [item for item in base if item.get("status") != "cancelled" and str(item.get("id") or "") not in remove_set]
    prepared_adds = _prepare_adds(adds)
    return [*kept, *prepared_adds], {str(item.get("id") or "") for item in prepared_adds}


def _finalize_adds(adds: list[dict], times: dict[str, dict]) -> None:
    for item in adds:
        hit = times.get(str(item.get("id") or ""))
        if not isinstance(hit, dict):
            continue
        start = _clock_minutes(hit.get("start"))
        end = _clock_minutes(hit.get("end"))
        if start is None or end is None or end <= start:
            # 兜底确保新增活动时长有效
            start = start if start is not None else DAY_START + 90
            end = start + _default_duration(item)
        item["day"] = int(hit.get("day") or item.get("day") or 1)
        item["start"] = _format(start)
        item["end"] = _format(end)
        item["duration_min"] = max(1, end - start)


async def arrange_after_change(
    runtime,
    owner_id,
    plan: dict,
    *,
    trip_id=None,
    adds: list[dict] | None = None,
    remove_ids: list[str] | None = None,
    key: str = "",
    hint: str = "",
    requested_day: int | None = None,
) -> dict:
    """作用：增删景点后给出完整的时间安排（模型优先，路程感知确定性排期兜底）。
    输入：当前计划、要新增的活动（可带推荐时段）、要删除的活动编号、幂等前缀、用户原话和可选指定第几天。
    输出：{"times": {activity_id: {day,start,end}}, "source": "model"|"fallback", ...}。
    """
    prepared_adds = _prepare_adds(adds or [])
    collection, add_ids = _collection(plan, None, prepared_adds, remove_ids)
    collection = [item for item in collection if str(item.get("id") or "") not in add_ids] + prepared_adds
    max_day = _day_count(plan, collection)
    collection = [item for item in collection if str(item.get("id") or "") in add_ids or _in_trip_day(item, max_day)]
    explicit_day = requested_day if requested_day is not None else extract_explicit_day(hint, max_day)
    model_raw = None
    matrix: dict[tuple[str, str], int] = {}
    coords: dict[str, str] = {}
    if collection:
        matrix, coords, route_calls = _build_travel_matrix(runtime, owner_id, trip_id, plan, collection, add_ids, key)
        model_raw = await _call_replan_model(
            runtime,
            owner_id,
            key,
            _prompt_lines(plan, collection, add_ids, hint, explicit_day, matrix, coords),
        )
    return _arrange_with_collection(
        runtime, owner_id, trip_id, plan, prepared_adds, remove_ids, collection, add_ids,
        hint=hint, key=key, model_raw=model_raw, explicit_day=explicit_day, max_day=max_day,
        matrix=matrix, coords=coords,
    )


def _arrange_with_collection(
    runtime, owner_id, trip_id, plan, prepared_adds, remove_ids, collection, add_ids, *,
    hint, key, model_raw, explicit_day, max_day, matrix=None, coords=None,
):
    explicit_map = {str(item.get("id") or ""): explicit_day for item in prepared_adds} if explicit_day is not None else {}
    pinned_ids = set(explicit_map)
    pinned_day = explicit_day if pinned_ids else None
    sources: list[tuple[str, dict | None]] = []
    if isinstance(model_raw, dict):
        sources.append(("model", model_raw))
    sources.append(("fallback", None))
    for source, raw in sources:
        parsed = None
        if raw is not None:
            parsed = _model_orders(raw, collection, max_day, pinned_ids, pinned_day)
            if parsed is None:
                continue
            orders, desired = parsed
        else:
            orders, desired = _fallback_orders(collection, add_ids, pinned_ids, pinned_day, max_day, explicit_map, matrix)
        times = _schedule_orders(
            runtime, owner_id, trip_id, plan, collection, orders, desired,
            {str(act.get("id") or "") for act in collection if _is_fixed(act)},
            pinned_ids, pinned_day, max_day, key,
        )
        if times is not None:
            final_adds = copy.deepcopy(prepared_adds)
            _finalize_adds(final_adds, times)
            return {
                "times": times,
                "source": source,
                "adds": final_adds,
                "pinned_day": explicit_day,
                "pinned_ids": sorted(pinned_ids),
                "matrix": {f"{a}->{b}": int(v) for (a, b), v in (matrix or {}).items() if a < b},
                "coords": dict(coords or {}),
            }
    times = _best_effort_times(plan, collection, add_ids)
    final_adds = copy.deepcopy(prepared_adds)
    _finalize_adds(final_adds, times)
    return {
        "times": times,
        "source": "fallback_best_effort",
        "adds": final_adds,
        "pinned_day": explicit_day,
        "pinned_ids": sorted(pinned_ids),
        "infeasible": True,
        "matrix": {f"{a}->{b}": int(v) for (a, b), v in (matrix or {}).items() if a < b},
        "coords": dict(coords or {}),
    }


def arrange_deterministic(
    runtime,
    owner_id,
    trip_id,
    plan: dict,
    *,
    adds: list[dict] | None = None,
    remove_ids: list[str] | None = None,
    hint: str = "",
    key: str = "",
    activities: list[dict] | None = None,
) -> dict:
    """不调用模型的同步重排（自由文本改行程兜底用）。"""
    prepared_adds = _prepare_adds(adds or [])
    collection, add_ids = _collection(plan, activities, prepared_adds, remove_ids)
    collection = [item for item in collection if str(item.get("id") or "") not in add_ids] + prepared_adds
    max_day = _day_count(plan, collection)
    collection = [item for item in collection if str(item.get("id") or "") in add_ids or _in_trip_day(item, max_day)]
    explicit_day = extract_explicit_day(hint, max_day)
    matrix, coords, _calls = _build_travel_matrix(runtime, owner_id, trip_id, plan, collection, add_ids, key)
    return _arrange_with_collection(
        runtime, owner_id, trip_id, plan, prepared_adds, remove_ids, collection, add_ids,
        hint=hint, key=key, model_raw=None, explicit_day=explicit_day, max_day=max_day,
        matrix=matrix, coords=coords,
    )


def apply_arrangement_to_goal(
    goal: dict,
    base_activities: list[dict],
    adds: list[dict],
    arrangement: dict | None,
) -> dict:
    """把重排结果写入 goal：更新新增活动时间，并为被移动的原有活动追加改期/时长动作。"""
    if not isinstance(arrangement, dict):
        return goal
    times = arrangement.get("times") if isinstance(arrangement.get("times"), dict) else {}
    if not times:
        return goal
    goal["reorder"] = True  # 允许校验器按重排后的新开始时间恢复同日先后顺序
    by_name: dict[str, dict] = {}
    arranged_adds = [item for item in (arrangement.get("adds") or []) if isinstance(item, dict)]
    for key, value in times.items():
        source = None
        for candidate in [*base_activities, *adds, *arranged_adds]:
            if isinstance(candidate, dict) and str(candidate.get("id") or "") == str(key):
                source = candidate
                break
        if isinstance(source, dict) and str(source.get("name") or "").strip():
            by_name[str(source.get("name") or "").strip()] = value

    def hit_for(item: dict):
        hit = times.get(str(item.get("id") or ""))
        if isinstance(hit, dict):
            return hit
        return by_name.get(str(item.get("name") or "").strip())

    actions = list(goal.get("actions") or [])
    for act in base_activities:
        if not isinstance(act, dict):
            continue
        act_id = str(act.get("id") or "")
        hit = hit_for(act)
        if not isinstance(hit, dict) or _is_fixed(act):
            continue
        new_day = int(hit.get("day") or act.get("day") or 1)
        new_start = str(hit.get("start") or "").strip()
        new_end = str(hit.get("end") or "").strip()
        old_start = str(act.get("start") or "").strip()
        old_end = str(act.get("end") or "").strip()
        if not _clock_minutes(new_start) or not _clock_minutes(new_end):
            continue
        old_day = int(act.get("day") or 1)
        if new_day != old_day or (new_start and new_start != old_start):
            actions.append({"action": "reschedule", "activity_id": act_id, "start": new_start, "day": new_day})
        mid = _clock_minutes(new_start) or 0
        mend = _clock_minutes(new_end) or 0
        old_mid = _clock_minutes(old_start) or 0
        old_mend = _clock_minutes(old_end) or 0
        old_duration = max(0, old_mend - old_mid)
        new_duration = max(0, mend - mid)
        if new_duration != old_duration and new_duration > 0:
            actions.append({"action": "resize", "activity_id": act_id, "duration_min": new_duration})
    for item in adds:
        if not isinstance(item, dict):
            continue
        hit = hit_for(item)
        if not isinstance(hit, dict):
            continue
        start = str(hit.get("start") or "").strip()
        end = str(hit.get("end") or "").strip()
        start_min = _clock_minutes(start)
        end_min = _clock_minutes(end)
        if start_min is None or end_min is None or end_min <= start_min:
            continue
        item["day"] = int(hit.get("day") or item.get("day") or 1)
        item["start"] = start
        item["end"] = end
        item["duration_min"] = end_min - start_min
    if actions:
        goal["actions"] = actions
    return goal


async def arrange_for_pending_suggestions(runtime, owner_id, trip_id, *, names: list[str] | None = None, key: str = "", hint: str = "") -> dict | None:
    """为“把待确认推荐景点加入行程”准备重排方案；没有待加入推荐时返回 None。"""
    from app.services.pending_cards import read_pending
    from app.services.plans import read_plan
    from app.services.trip_chat import _select_suggestions, _suggestion_activities

    try:
        current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    except Exception:
        return None
    if not current:
        return None
    plan = current.get("plan") or {}
    activities = [item for item in (plan.get("activities") or []) if isinstance(item, dict) and item.get("status") != "cancelled"]
    pending = read_pending(runtime, owner_id, trip_id) or {}
    suggested = [item for item in (pending.get("suggested") or []) if isinstance(item, dict) and item.get("name")]
    if names:
        suggested = _select_suggestions(suggested, names)
    if not suggested:
        return None
    adds, _ = _suggestion_activities(suggested, activities, plan)
    if not adds:
        return None
    return await arrange_after_change(runtime, owner_id, plan, trip_id=trip_id, adds=adds, remove_ids=[], key=key, hint=hint)


def arrange_for_pending_suggestions_sync(runtime, owner_id, trip_id, *, names: list[str] | None = None, key: str = "", hint: str = "") -> dict | None:
    """同步确定性版本：模型不可用时仍能按真实路程重排加入推荐。"""
    from app.services.pending_cards import read_pending
    from app.services.plans import read_plan
    from app.services.trip_chat import _select_suggestions, _suggestion_activities

    try:
        current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    except Exception:
        return None
    if not current:
        return None
    plan = current.get("plan") or {}
    activities = [item for item in (plan.get("activities") or []) if isinstance(item, dict) and item.get("status") != "cancelled"]
    pending = read_pending(runtime, owner_id, trip_id) or {}
    suggested = [item for item in (pending.get("suggested") or []) if isinstance(item, dict) and item.get("name")]
    if names:
        suggested = _select_suggestions(suggested, names)
    if not suggested:
        return None
    adds, _ = _suggestion_activities(suggested, activities, plan)
    if not adds:
        return None
    return arrange_deterministic(runtime, owner_id, trip_id, plan, adds=adds, remove_ids=[], hint=hint, key=key, activities=activities)


async def arrange_for_edit_text(runtime, owner_id, trip_id, text: str, *, key: str = "") -> dict | None:
    """自由文本“加/删景点”前准备重排方案；不从文本中解析出增删时返回 None。"""
    from app.services.plans import read_plan
    from app.services.trip_chat import _edit_requests, _find_activity_in_list, _match_activity

    try:
        current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    except Exception:
        return None
    if not current:
        return None
    plan = current.get("plan") or {}
    activities = [item for item in (plan.get("activities") or []) if isinstance(item, dict) and item.get("status") != "cancelled"]
    try:
        removes, adds = _edit_requests(runtime, text)
    except Exception:
        return None
    if not removes and not adds:
        return None
    remove_ids: list[str] = []
    for name in removes:
        hit = _find_activity_in_list(activities, target_name=str(name or ""))
        if isinstance(hit, dict) and str(hit.get("id") or "") and str(hit.get("id")) not in remove_ids:
            remove_ids.append(str(hit.get("id")))
    add_acts: list[dict] = []
    for item in adds:
        name = str(item.get("name") or "").strip()
        if not name or _match_activity(activities, name):
            continue
        if any(str(row.get("name") or "") == name for row in add_acts):
            continue
        row = copy.deepcopy(item)
        row.setdefault("id", f"new-{uuid.uuid4().hex[:8]}")
        row.setdefault("place", name)
        row.setdefault("kind", "visit")
        add_acts.append(row)
    if not remove_ids and not add_acts:
        return None
    return await arrange_after_change(runtime, owner_id, plan, trip_id=trip_id, adds=add_acts, remove_ids=remove_ids, key=key, hint=text)
