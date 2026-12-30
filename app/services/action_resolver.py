"""R13 通用对话动作解析与执行。

支持 search, select, detail, more, refine, replace, cancel, confirm, reject。
规则解析优先保证离线 fixture 可复现，模型只提议动作和参数；候选定位、归属、
版本、有效期和权限都由服务端用 ContextManager 的工作记忆校验。
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone

from app.services.context_manager import (
    ContextManager,
    TravelContext,
    active_activity_names,
    find_candidate_in_text,
    ordered_candidates,
    resolve_candidate,
)
from app.services.trip_drafts import (
    _activity,
    _cn_number,
    _normalize_place,
    read_pending_draft,
    save_draft,
    save_pending_draft,
    validate_draft,
)
from app.services.trips import TripError

ACTIONS = {"search", "select", "detail", "more", "refine", "replace", "cancel", "confirm", "reject"}

_ORDINAL_RE = re.compile(r"第\s*([一二两三四五六七八九十\d]{1,3})\s*(?:个|家|班|趟|条|处|项|位|间|座|种)?(?![天日晚号站次月年周点])")
_BARE_ORDINAL_RE = re.compile(r"^\s*([一二两三四五六七八九十\d]{1,3})\s*(?:个|家|班|趟|条|处|项|位|间|座)?\s*(?:吧|呗|了)?[。！!，,~～\s]*$")
_DETAIL_RE = re.compile(r"(详情|详细|房型|时刻表|营业时间|介绍|价格明细|看看第|看一下第|查一下第|看看这|看一下这)")
_MORE_RE = re.compile(
    r"(还有吗|还有么|还有没有|还有别的|还有其他的|还有哪些|还有呢|继续推荐|继续给|继续看|再推荐|再给|再列|下一页|下一批|换一批|多推荐|其他的呢|别的呢)"
)
_CHEAP_RE = re.compile(r"(便宜|省钱|最低价|性价比|经济实惠|实惠|低价)")
_EXPENSIVE_RE = re.compile(r"(贵一点|贵些|高档|豪华|贵一点的)")
_NEAR_RE = re.compile(r"(近一点|近点|更近|近一些|太远了)")
_FAR_RE = re.compile(r"(远一点|远点|扩大范围|范围大一点|大一点|扩大)")
_CANCEL_RE = re.compile(r"^(算了|不用了|不要了|取消|先不查了|不查了|先不用|不用查了|别查了|不选了|先这样|就这样吧)[。！!，,~～\s]*$")
_CONFIRM_RE = re.compile(
    r"^(确认|确认加入|确认添加|确认吧|确认一下|好的|好吧|可以|同意|没问题|就这个|就这样|按这个来|用这个|加入|加入行程|加入草案|加上|对的|是的)[。！!，,~～\s]*$"
)
_REJECT_RE = re.compile(r"^(不要了|算了|不用了|取消|不加了|先不加|不加入|不调整|先不用|别加|不选这家|不选这个|不选)[。！!，,~～\s]*$")
_DOMAIN_TRAIN_RE = re.compile(r"(火车|高铁|动车|列车|车次|火车票|车票|班次)")
_DOMAIN_HOTEL_RE = re.compile(r"(酒店|宾馆|民宿|客栈|旅馆|住宿|房型|住哪)")
_DOMAIN_NEARBY_RE = re.compile(r"(附近|周边|旁边|景点|好玩|美食|餐厅|咖啡|公园|博物馆|商场|书店|古镇|寺庙)")
_SELECT_HINT_RE = re.compile(r"(选|选择|就要|要这|要那|就这|就那|还是第|换成第|换成这|换成那|改选|定第|就定|就住|就坐)")
_NEARBY_REQUEST_RE = re.compile(
    r"(?:附近|周边|旁边).{0,12}(?:推荐|有什么|有哪些|好玩|逛逛|转转|找|想看|景点|美食|餐厅|咖啡|公园|博物馆|商场|书店|古镇|寺庙|地方|一圈)"
    r"|(?:推荐|找|看看|查查|想找|想看|有什么|有哪些|逛逛|转转|去).{0,12}(?:附近|周边|旁边)"
)
_NEARBY_CATEGORY_RE = re.compile(r"(美食|好吃|餐厅|吃饭|咖啡|小吃|景点|好玩|公园|博物馆|商场|超市|书店|古镇|寺庙|酒店|宾馆|厕所|地铁|停车)")
_NEARBY_CENTER_CLEAN_RE = re.compile(
    r"(?:推荐|帮我|帮忙|查一下|查查|搜一下|搜搜|找一下|找找|看看|看一下|了解一下|请问|想知道|想找|想看|想去|找个|找个地方|找一下|一下|"
    r"附近|周边|旁边|周围|的|里|上|中|有什么|有哪些|有没有|好玩|好吃|景点|美食|餐厅|咖啡|咖啡店|公园|博物馆|商场|书店|古镇|寺庙|地方|"
    r"逛逛|转转|走走|哪里|哪儿|什么|一些|几个|地方吧|吧|呢|吗|呀|啊|一圈|附近景点)"
)


def _now_dt(runtime) -> datetime:
    clock = getattr(runtime, "clock", None)
    now = clock() if callable(clock) else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now


def _parse_iso(value) -> datetime | None:
    try:
        text = str(value or "").strip()
        if not text:
            return None
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _extract_index(text: str) -> int | None:
    found = _ORDINAL_RE.search(text or "")
    if found:
        return _cn_number(found.group(1))
    bare = _BARE_ORDINAL_RE.match(text or "")
    if bare:
        return _cn_number(bare.group(1))
    return None


def parse_radius_m(text: str) -> int | None:
    """作用：从自然语言里取半径；没有明确距离/步行分钟时返回 None。
    输入：text。
    输出：米或 None。步行时间按约 80 米/分钟换算。
    """
    spoken = str(text or "")
    distance = re.search(r"(\d+(?:\.\d+)?|[一二两三四五六七八九十]{1,3})\s*(公里|千米|km|KM|Km|米|m|M)", spoken)
    if distance:
        raw = distance.group(1)
        value = float(raw) if re.fullmatch(r"\d+(?:\.\d+)?", raw) else float(_cn_number(raw) or 0)
        if value > 0:
            unit = distance.group(2).lower()
            meters = int(value * 1000) if unit in {"公里", "千米", "km"} else int(value)
            return max(100, min(50000, meters))
    walk = re.search(r"(?:步行|走路|走)\s*(\d+|[一二两三四五六七八九十]{1,3})\s*(?:分钟|min|分)", spoken)
    if not walk:
        walk = re.search(r"(\d+|[一二两三四五六七八九十]{1,3})\s*分钟(?:内|以内|左右)?", spoken)
    if walk:
        raw = walk.group(1)
        minutes = int(raw) if raw.isdigit() else int(_cn_number(raw) or 0)
        if minutes > 0:
            return max(100, min(5000, minutes * 80))
    return None


def _parse_category(text: str) -> str:
    from app.services.amap_chat import _parse_nearby_category

    return _parse_nearby_category(text)


def _extract_center(text: str, city: str = "") -> str:
    spoken = str(text or "").strip()
    if not spoken:
        return ""
    try:
        from app.services.itinerary_planner import extract_origin

        origin = extract_origin(spoken, city)
        if origin:
            return origin.strip()
    except Exception:
        pass
    patterns = (
        r"(?:我在|现在在|目前在|人在|位于|到了|住在)\s*([^，,。！？?？\s]{2,15}?)\s*(?:附近|周边|旁边|周围|这里|这边|门口)",
        r"(?:从|在|到|去)\s*([^，,。！？?？\s]{2,15}?)\s*(?:附近|周边|旁边|周围)",
        r"([^，,。！？?？\s]{2,15}?)\s*(?:附近|周边|旁边|周围)",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, spoken):
            raw = str(match.group(1) or "").strip()
            raw = re.sub(r"^(?:请问|帮我|想|要|去|到|在|从|的|那个|这个|一下)", "", raw).strip()
            for name in ([city] if city else []) + [city.rstrip("市") if city else ""]:
                if name:
                    raw = raw.replace(name, "")
            raw = _NEARBY_CENTER_CLEAN_RE.sub("", raw)
            raw = re.sub(r"[\s，,。！？?？；;：:、]+", "", raw)
            if 2 <= len(raw) <= 15 and raw not in {
                "这里", "那里", "我", "我们", "这个", "那个", "当前位置", "当前", "附近", "周边", "景点", "美食",
            } and not _NEARBY_CATEGORY_RE.fullmatch(raw):
                return raw
    return ""


def _target_task(text: str, ctx: TravelContext, explicit_task: str | None = None) -> str | None:
    if explicit_task:
        return explicit_task
    domain = None
    if _DOMAIN_HOTEL_RE.search(text):
        domain = "hotel_search"
    elif _DOMAIN_TRAIN_RE.search(text):
        domain = "train_search"
    elif _DOMAIN_NEARBY_RE.search(text) and not re.search(r"(酒店|火车|高铁|动车|民宿|客栈|宾馆)", text):
        domain = "nearby_search"
    tasks = ctx.tasks
    if domain and domain in tasks:
        return domain
    active = ctx.active_task
    if active and active in tasks:
        return active
    if domain:
        return domain
    return None


def _action_from_model_hint(hint: dict | None) -> dict | None:
    if not isinstance(hint, dict):
        return None
    action = str(hint.get("action") or "").strip()
    if action not in ACTIONS:
        return None
    task = str(hint.get("task") or "").strip() or None
    if task not in {None, "train_search", "hotel_search", "nearby_search", "poi_search"}:
        task = None
    out = {"action": action, "task": task, "source": "model", "raw": ""}
    index = hint.get("index")
    if index is not None:
        try:
            out["index"] = int(index)
        except (TypeError, ValueError):
            pass
    name = str(hint.get("name") or "").strip()
    if name:
        out["name"] = name[:40]
    filters = hint.get("filters")
    if isinstance(filters, dict):
        allowed = {}
        for key in ("sort", "radius_m", "category", "center", "keyword"):
            if key in filters and filters[key] not in (None, ""):
                allowed[key] = filters[key]
        if allowed:
            out["filters"] = allowed
    return out


def detect_action(spoken: str, ctx: TravelContext, model_hint: dict | None = None) -> dict | None:
    """作用：解析用户话语的动作意图，明确动作优先于通用关键词搜索。
    输入：spoken、ctx、可选的模型动作提议（只作为线索）。
    输出：动作字典；无动作时为空。
    """
    text = (spoken or "").strip()
    if not text:
        return _action_from_model_hint(model_hint)
    pending_selection = ctx.pending_selection

    # 1) 待确认选择的确认/拒绝优先，避免在草案里“取消”误删整份草案。
    if pending_selection:
        if _CONFIRM_RE.fullmatch(text):
            return {"action": "confirm", "task": pending_selection.get("task"), "source": "rule", "raw": text}
        if _REJECT_RE.fullmatch(text) and not _SELECT_HINT_RE.search(text):
            return {"action": "reject", "task": pending_selection.get("task"), "source": "rule", "raw": text}

    # 2) 附近推荐的追问回答：正在等范围/位置时，把这句话当作补充条件。
    active = ctx.active_task
    active_task = ctx.task(active)
    if active == "nearby_search" and active_task and active_task.get("pending_ask"):
        if not _CANCEL_RE.fullmatch(text):
            has_new = bool(
                parse_radius_m(text)
                or _extract_center(text, ctx.city)
                or _parse_category(text)
                or re.search(r"(附近|周边|旁边|公里|千米|米|分钟)", text)
            )
            if has_new:
                return {"action": "nearby_answer", "task": "nearby_search", "source": "rule", "raw": text}

    # 3) 明确附近推荐请求（优先于普通“附近”高德查询，先澄清范围）。
    if _NEARBY_REQUEST_RE.search(text) and not re.search(r"(天气|气温|温度|火车|高铁|动车|酒店|住宿|房型|步行到|怎么走|走过去|走到)", text):
        return {"action": "search", "task": "nearby_search", "source": "rule", "raw": text}

    task_name = _target_task(text, ctx)
    task = ctx.task(task_name) if task_name else None

    # 4) 选择类表达：第二个 / 就这家 / 还是第一家吧 / 换成第二个 / 我选X / 刚才那个高铁
    ordinal = _extract_index(text)
    select_hint = bool(_SELECT_HINT_RE.search(text))
    recent_hint = re.search(r"(刚才|刚刚|之前|前面|上次)(?:那个|那趟|那家|说的|查的)", text)
    detail_hint = bool(_DETAIL_RE.search(text))
    # “看看第 1 家”偏详情；“选第 2 家/第 2 个”偏选择
    if ordinal is not None and (detail_hint or re.match(r"^\s*(?:看看|看一下|查一下|瞧瞧|了解)", text)):
        return {"action": "detail", "task": task_name, "index": ordinal, "source": "rule", "raw": text}
    if ordinal is not None and not (re.search(r"第\s*[一二三四五六七八九十\d]+\s*(?:家|个)?\s*附近", text)):
        if select_hint or _BARE_ORDINAL_RE.match(text) or re.search(r"第\s*[一二三四五六七八九十\d]+\s*(?:个|家|班|趟|条)?\s*(?:吧|呗|就|$|[，,。！!])", text):
            return {"action": "select", "task": task_name, "index": ordinal, "source": "rule", "raw": text}
        if task_name:
            return {"action": "select", "task": task_name, "index": ordinal, "source": "rule", "raw": text}
    if recent_hint and task_name:
        return {"action": "select", "task": task_name, "recent": True, "source": "rule", "raw": text}
    if task_name and re.search(r"(就这家|就这个|就这趟|就它|就要这家|就要这个|这家吧|这个吧|那个吧|就选它|就选这个|就选这家|还是这家吧|还是那个吧)", text):
        return {"action": "select", "task": task_name, "source": "rule", "raw": text}
    if task_name and re.search(r"(我选|我就要|就要|选这|选那|选择)", text):
        name, _err = find_candidate_in_text(task, text)
        out = {"action": "select", "task": task_name, "source": "rule", "raw": text}
        if ordinal is not None:
            out["index"] = ordinal
        elif name is not None:
            out["candidate_id"] = name.get("candidate_id")
        else:
            out["name"] = re.sub(r"^.*?(?:我选|我就要|就要|选择|选)\s*", "", text).strip(" 吧呢啊。！!，,")
        return out

    # 5) 续推、修改、详情（动作优先于搜索关键词）
    if task_name and _DETAIL_RE.search(text):
        out = {"action": "detail", "task": task_name, "source": "rule", "raw": text}
        if ordinal is not None:
            out["index"] = ordinal
        else:
            hit, _err = find_candidate_in_text(task, text)
            if hit is not None:
                out["candidate_id"] = hit.get("candidate_id")
        return out
    if task_name and _MORE_RE.search(text):
        return {"action": "more", "task": task_name, "source": "rule", "raw": text}
    if task_name and (_CHEAP_RE.search(text) or _EXPENSIVE_RE.search(text) or _NEAR_RE.search(text) or _FAR_RE.search(text)):
        out = {"action": "refine", "task": task_name, "source": "rule", "raw": text, "filters": {}}
        if _CHEAP_RE.search(text):
            out["filters"]["sort"] = "cheap"
        elif _EXPENSIVE_RE.search(text):
            out["filters"]["sort"] = "expensive"
        radius = parse_radius_m(text)
        if radius is None:
            base_radius = int(((task or {}).get("conditions") or {}).get("radius_m") or 0)
            if _NEAR_RE.search(text) and base_radius:
                radius = max(100, int(base_radius * 0.5))
            elif _FAR_RE.search(text) and base_radius:
                radius = min(50000, int(base_radius * 2))
        if radius is not None:
            out["filters"]["radius_m"] = radius
        if out["filters"]:
            return out
    if task_name and re.search(r"(换个|换成|换一家|换一个|换一种|改成|改看|来点|看看别的|换个类型)", text):
        category = _parse_category(text)
        radius = parse_radius_m(text)
        out = {"action": "refine", "task": task_name, "source": "rule", "raw": text, "filters": {}}
        if category and task_name == "nearby_search":
            out["filters"]["category"] = category
        if radius is not None:
            out["filters"]["radius_m"] = radius
        if out["filters"]:
            return out
        if task_name in {"train_search", "hotel_search", "nearby_search"}:
            if re.search(r"(换一家|换一个|换个|换一种|看看别的)", text) and "便宜" not in text:
                return {"action": "more", "task": task_name, "source": "rule", "raw": text}
        return out

    # 6) 取消/拒绝
    if _CANCEL_RE.fullmatch(text) and (
        pending_selection
        or (active_task and (active_task.get("pending_ask") or active_task.get("displayed_ids")))
    ):
        return {"action": "cancel", "task": active or task_name, "source": "rule", "raw": text}

    # 7) 附近类别/半径补充（已有 active nearby，用户直接改条件或补充信息）
    if active == "nearby_search" and active_task:
        radius = parse_radius_m(text)
        category = _parse_category(text)
        if radius is not None or (category and _NEARBY_CATEGORY_RE.search(text)):
            filters = {}
            if radius is not None:
                filters["radius_m"] = radius
            if category:
                filters["category"] = category
            return {"action": "refine", "task": "nearby_search", "filters": filters, "source": "rule", "raw": text}

    # 8) 模型提议兜底：参数必须由服务端再校验
    return _action_from_model_hint(model_hint)


# ---------- 通用候选与提案工具 ----------


def _candidate_data(candidate: dict) -> dict:
    return candidate if isinstance(candidate, dict) else {}


def _candidate_label(task_name: str, data: dict) -> str:
    if task_name == "train_search":
        train_no = str(data.get("train_no") or "车次")
        dep = str(data.get("from_station") or "")
        arr = str(data.get("to_station") or "")
        dep_at = str(data.get("depart_at") or "")
        arr_at = str(data.get("arrive_at") or "")
        price_fen = data.get("lowest_price_fen")
        price = f"，最低约 {price_fen / 100:g} 元" if isinstance(price_fen, int) else "，价格待核实"
        return f"{train_no} {dep} {dep_at} → {arr} {arr_at}{price}"
    if task_name == "hotel_search":
        name = str(data.get("name") or data.get("hotel_name") or "酒店")
        nights = data.get("nights")
        total_fen = data.get("total_fen")
        price = f"{total_fen / 100:g} 元" if isinstance(total_fen, int) else "价格待核实"
        span = f"{nights} 晚，" if nights else ""
        return f"{name}，{span}{price}"
    name = str(data.get("name") or "地点")
    reason = str(data.get("reason") or data.get("address") or "")
    return f"{name}" + (f"（{reason}）" if reason else "")


def _format_task_items(task_name: str, items: list[dict], head: str) -> str:
    if not items:
        return head
    lines = [head]
    for index, item in enumerate(items, 1):
        data = _candidate_data(item)
        if task_name == "nearby_search":
            name = str(data.get("name") or "地点")
            extra = []
            if isinstance(data.get("origin_distance_m"), int):
                extra.append(f"距出发点约 {data['origin_distance_m']} 米")
            elif isinstance(data.get("distance_m"), int):
                extra.append(f"约 {data['distance_m']} 米")
            if data.get("reason"):
                extra.append(str(data["reason"]))
            elif data.get("address"):
                extra.append(str(data["address"]))
            lines.append(f"{index}. {name}" + (f"　{'；'.join(extra)}" if extra else ""))
        else:
            lines.append(f"{index}. {_candidate_label(task_name, data)}")
    return "\n".join(lines)


def _realtime_expired(task: dict, runtime) -> bool:
    valid_until = _parse_iso(task.get("valid_until"))
    if valid_until is None:
        return False
    return valid_until <= _now_dt(runtime)


def _rebuild_train_task(task: dict, result: dict) -> tuple[dict, list[dict]]:
    from app.services.train_chat import train_candidate_id

    params = dict((task.get("conditions") or {}).get("params") or {})
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    candidates = []
    for item in items[:6]:
        data = dict(item)
        cid = train_candidate_id(data, params)
        data["candidate_id"] = cid
        candidates.append(data)
    order = [str(item.get("candidate_id")) for item in candidates]
    new_task = dict(task)
    new_task["conditions"] = {**(task.get("conditions") or {}), "params": params}
    new_task["candidates"] = candidates
    new_task["display_order"] = order
    new_task["displayed_ids"] = order
    new_task["cursor"] = len(order)
    new_task["query_id"] = task.get("query_id") or f"q-{uuid.uuid4().hex[:12]}"
    new_task["observed_at"] = str(result.get("observed_at") or "")
    new_task["valid_until"] = str(result.get("valid_until") or "")
    new_task["pending_ask"] = ""
    return new_task, candidates


def _rebuild_hotel_task(task: dict, result: dict) -> tuple[dict, list[dict]]:
    from app.services.hotel_chat import hotel_candidate_id

    params = dict((task.get("conditions") or {}).get("params") or {})
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    candidates = []
    for item in items[:6]:
        data = dict(item)
        cid = hotel_candidate_id(data, params)
        data["candidate_id"] = cid
        candidates.append(data)
    order = [str(item.get("candidate_id")) for item in candidates]
    new_task = dict(task)
    new_task["conditions"] = {**(task.get("conditions") or {}), "params": params}
    new_task["candidates"] = candidates
    new_task["display_order"] = order
    new_task["displayed_ids"] = order
    new_task["cursor"] = len(order)
    new_task["query_id"] = task.get("query_id") or f"q-{uuid.uuid4().hex[:12]}"
    new_task["observed_at"] = str(result.get("observed_at") or "")
    new_task["valid_until"] = str(result.get("valid_until") or "")
    new_task["pending_ask"] = ""
    return new_task, candidates


def context_save_task(ctx: TravelContext, task_name: str, task: dict, *, expected_version=None) -> dict | None:
    """薄封装：按工作记忆版本保存，返回带新版本的任务。"""
    payload = {k: v for k, v in task.items() if k not in {"version", "created_at", "updated_at", "task"}}
    return ContextManager.save_task(ctx, task_name, payload, expected_version=expected_version)


def _ensure_fresh(runtime, ctx: TravelContext, task_name: str, candidate: dict, key: str) -> tuple[dict | None, dict | None, str]:
    """写提案前核验实时票价/房价有效期；过期则重新查询并只认同一稳定 ID。
    返回 (task, candidate, error_text)。error_text 非空表示需要向用户说明。
    """
    task = ctx.task(task_name)
    if not task:
        return None, None, "这次查询的候选已经失效，请重新查询。"
    if task_name not in {"train_search", "hotel_search"} or not _realtime_expired(task, runtime):
        return task, candidate, ""
    params = dict((task.get("conditions") or {}).get("params") or {})
    if not params:
        return task, candidate, ""
    try:
        from app.tools.gateway import lookup

        operation = "train" if task_name == "train_search" else "hotel"
        result = lookup(
            runtime,
            ctx.owner_id,
            {"operation": operation, "params": params},
            f"{key}-r13-refresh-{uuid.uuid4().hex[:8]}",
        )
    except Exception as exc:
        return None, None, f"实时价格核验没有成功（{getattr(exc, 'code', 'ERROR')}），这份提案没有生成，请稍后再试。"
    status = str(result.get("status") or "")
    if status not in {"ok", "partial"}:
        return None, None, "刚才查到的价格已经过期，重新核验暂时没有拿到有效结果，请重新查询。"
    if task_name == "train_search":
        new_task, _items = _rebuild_train_task(task, result)
    else:
        new_task, _items = _rebuild_hotel_task(task, result)
    cid = str(candidate.get("candidate_id") or "")
    fresh_candidate, _err = resolve_candidate(new_task, candidate_id=cid)
    if fresh_candidate is None:
        context_save_task(ctx, task_name, new_task, expected_version=task.get("version"))
        return None, None, "刚才那个选项已经查不到了，价格或库存有变化，我保留了最新查询结果，请重新确认要选哪一个。"
    saved = context_save_task(ctx, task_name, new_task, expected_version=task.get("version"))
    if saved is None:
        return None, None, "候选状态刚被其他操作更新了，请再说一次要选哪一个。"
    fresh_candidate, _err = resolve_candidate(saved, candidate_id=cid)
    return saved, fresh_candidate or candidate, ""


def _time_hhmm(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.search(r"(\d{1,2})[:：](\d{2})", text)
    if match:
        return f"{int(match.group(1)):02d}:{match.group(2)}"
    match = re.search(r"(\d{1,2})\s*点", text)
    if match:
        return f"{int(match.group(1)):02d}:00"
    return ""


def _parse_iso_date(value: str):
    from datetime import date as _date

    raw = str(value or "").strip()[:10]
    if not raw:
        return None
    try:
        return _date.fromisoformat(raw)
    except ValueError:
        return None


def _day_for_date(date_value: str, ctx: TravelContext) -> int:
    """把车次/住宿的绝对日期换算成行程日编号。

    日期在行程范围内返回 1..N；早于出发日返回 0 或负数（行程前锚点），晚于返程日返回大于 N 的值（行程后锚点），
    避免把提前一天的火车错误塞进行程第 1 天触发误报重叠。
    """
    dates = [str(item)[:10] for item in (ctx.dates or []) if str(item)]
    raw = str(date_value or "")[:10]
    if not raw:
        return 1
    if raw in dates:
        return dates.index(raw) + 1
    target = _parse_iso_date(raw)
    start = _parse_iso_date(dates[0]) if dates else None
    if target is not None and start is not None:
        return 1 + (target - start).days
    return 1


def _make_activity(task_name: str, data: dict, ctx: TravelContext, prefix: str = "r13") -> dict:
    act_id = f"{prefix}-{uuid.uuid4().hex[:8]}"
    if task_name == "train_search":
        conditions = (ctx.task(task_name) or {}).get("conditions") or {}
        params = conditions.get("params") or {}
        train_no = str(data.get("train_no") or "车次")
        name = train_no if train_no.endswith(("次", "列车")) else f"{train_no}次列车"
        from_station = str(data.get("from_station") or "")
        to_station = str(data.get("to_station") or "")
        place = f"{from_station}→{to_station}" if from_station or to_station else name
        depart_date = str(params.get("departureDate") or data.get("departureDate") or data.get("depart_date") or "").strip()[:10]
        day = _day_for_date(depart_date, ctx)
        start = _time_hhmm(data.get("depart_at")) or "09:00"
        end = _time_hhmm(data.get("arrive_at")) or start
        activity = _activity(act_id, name, place, day, start, aliases=[train_no, from_station, to_station])
        activity["end"] = end
        activity["kind"] = "train"
        activity["train_no"] = train_no
        activity["from_station"] = from_station
        activity["to_station"] = to_station
        if from_station:
            activity["from_ref"] = from_station
        if to_station:
            activity["to_ref"] = to_station
        if depart_date:
            activity["date"] = depart_date
            activity["depart_date"] = depart_date
            arrive_parsed = _parse_iso_date(data.get("arrive_date") or data.get("arrival_date") or "")
            if arrive_parsed is None:
                arrive_parsed = _parse_iso_date(depart_date)
                if arrive_parsed is not None and end < start:
                    from datetime import timedelta as _timedelta

                    arrive_parsed = arrive_parsed + _timedelta(days=1)
            if arrive_parsed is not None:
                activity["arrive_date"] = arrive_parsed.isoformat()
                if depart_parsed := _parse_iso_date(depart_date):
                    activity["end_day"] = day + (arrive_parsed - depart_parsed).days
        if end < start and "end_day" not in activity:
            activity["end_day"] = day + 1
        return activity
    if task_name == "hotel_search":
        conditions = (ctx.task(task_name) or {}).get("conditions") or {}
        params = conditions.get("params") or {}
        hotel_name = str(data.get("name") or data.get("hotel_name") or "酒店住宿")
        check_in = str(params.get("checkIn") or data.get("checkIn") or "")
        check_out = str(params.get("checkOut") or data.get("checkOut") or "")
        day = _day_for_date(check_in, ctx)
        start = "15:00"
        activity = _activity(act_id, hotel_name, hotel_name, day, start, aliases=[hotel_name, str(data.get("hotel_id") or "")])
        activity["end"] = start
        activity["kind"] = "lodging"
        if check_in:
            activity["date"] = check_in[:10]
        activity["hotel_id"] = str(data.get("hotel_id") or "")
        activity["check_in"] = check_in
        activity["check_out"] = check_out
        activity["checkin_time"] = start
        activity["checkout_time"] = "12:00"
        return activity
    name = str(data.get("name") or "推荐地点").strip()
    place = str(data.get("place") or name).strip()
    day = int(data.get("day") or 1)
    start = _time_hhmm(data.get("start")) or "10:00"
    end = _time_hhmm(data.get("end")) or start
    activity = _activity(act_id, name, place, max(1, day), start, aliases=[str(data.get("address") or "")])
    activity["end"] = end
    return activity


def _same_activity(activities: list[dict], activity: dict) -> bool:
    target_name = _normalize_place(str(activity.get("name") or ""))
    target_place = _normalize_place(str(activity.get("place") or ""))
    for item in activities or []:
        if not isinstance(item, dict) or item.get("status") == "cancelled":
            continue
        name = _normalize_place(str(item.get("name") or ""))
        place = _normalize_place(str(item.get("place") or ""))
        if target_name and name and (target_name == name or (len(target_name) >= 3 and (target_name in name or name in target_name))):
            return True
        if target_place and place and len(target_place) >= 2 and target_place == place:
            return True
    return False


def _summary_for_selection(task_name: str, data: dict) -> str:
    if task_name == "train_search":
        train_no = str(data.get("train_no") or "车次")
        return f"加入 {train_no}：{data.get('from_station') or ''} {data.get('depart_at') or ''} → {data.get('to_station') or ''} {data.get('arrive_at') or ''}（仅行程安排，未购票）"
    if task_name == "hotel_search":
        name = str(data.get("name") or data.get("hotel_name") or "酒店")
        return f"加入住宿：{name}（仅行程安排，未预订）"
    return f"加入推荐地点：{data.get('name') or '地点'}"


def _save_draft_with_activity(ctx: TravelContext, activity: dict) -> tuple[dict | None, str]:
    if not ctx.thread_id:
        return None, "没有挂到会话上，暂时不能写入草案。"
    pending = read_pending_draft(ctx.runtime, ctx.owner_id, ctx.thread_id)
    if not pending:
        return None, "当前还没有行程草案。先告诉我目的地和日期，建好草案后再把这项加进去。"
    base = dict(pending)
    existing = [dict(item) for item in (base.get("activities") or []) if isinstance(item, dict)]
    if _same_activity(existing, activity):
        return None, "这项已经在草案里了，没有重复加入。"
    merged_acts = existing + [activity]
    city = str(base.get("city") or "").strip()
    if city:
        fields = {
            "city": city,
            "dates": [str(item) for item in (base.get("dates") or []) if item],
            "party_size": int(base.get("party_size") or 1),
            "budget_fen": int(base.get("budget_fen") or 0),
            "days": int(base.get("days") or max(1, len(base.get("dates") or []) or 1)),
            "activities": merged_acts,
            "title": str(base.get("title") or f"{city} · 新行程"),
        }
        try:
            validated = validate_draft(fields)
            saved = save_draft(ctx.runtime, ctx.owner_id, validated, draft_id=base.get("draft_id"))
            pending_body = {**base, **saved}
            pending_body.pop("ask", None)
            save_pending_draft(ctx.runtime, ctx.owner_id, ctx.thread_id, pending_body)
            return saved, ""
        except TripError as exc:
            return None, f"写入草案失败（{exc.code}），草案保持原样。"
        except Exception:
            return None, "写入草案失败，草案保持原样。"
    # 草案字段还没齐时，先把活动挂在待补全状态里，字段齐了再统一校验。
    base["activities"] = merged_acts
    save_pending_draft(ctx.runtime, ctx.owner_id, ctx.thread_id, base)
    return None, ""


def _create_selection_proposal(runtime, ctx: TravelContext, spoken: str, key: str, task_name: str, candidate: dict) -> dict:
    from app.services.trip_chat import _store_proposal

    data = _candidate_data(candidate)
    cid = str(data.get("candidate_id") or candidate.get("candidate_id") or "")
    label = _candidate_label(task_name, data)
    activity = _make_activity(task_name, data, ctx)
    summary = _summary_for_selection(task_name, data)
    if _same_activity(ctx.activities, activity):
        return {"action": "chat", "text": f"「{activity.get('name')}」看起来已经在行程里了，不需要重复加入。"}
    index_text = f"第 {candidate.get('index') or ''} 项：" if candidate.get("index") else ""

    if ctx.trip_id and ctx.plan_record is not None:
        from app.agents.planner.service import create_proposal

        try:
            created = create_proposal(
                runtime,
                ctx.owner_id,
                uuid.UUID(str(ctx.trip_id)),
                f"{key}-r13-sel-{task_name}",
                {"base_revision": int(ctx.revision or 0), "goal": {"keep_locks": True, "add_activities": [activity]}},
            )
        except TripError as exc:
            return {"action": "chat", "text": _proposal_error_text(exc.code)}
        if created.get("status") != "needs_confirmation":
            reasons = created.get("reasons") or []
            return {
                "action": "chat",
                "text": f"这次加入暂时不能提交：{'、'.join(str(item) for item in reasons) if reasons else '行程校验未通过'}。",
                "suggestions": [],
            }
        try:
            proposal = _store_proposal(runtime, ctx.owner_id, ctx.trip_id, created, summary)
        except TripError as exc:
            return {"action": "chat", "text": _proposal_error_text(exc.code)}
        record = {
            "kind": "selection",
            "scope": "trip",
            "task": task_name,
            "candidate_id": cid,
            "candidate": data,
            "activity": activity,
            "proposal_id": proposal.get("proposal_id"),
            "base_revision": proposal.get("base_revision"),
            "preview_ref": proposal.get("preview_ref"),
            "summary": summary,
        }
        ctx.set_pending_action(record)
        _mark_selected(ctx, task_name, cid)
        out = {
            "action": "plan.propose",
            "proposal": proposal,
            "text": (
                f"已选中{index_text}{label}。已生成待确认提案：{summary}。"
                "确认前正式行程不变，回复“确认”后生效；加入行程只代表行程安排，不代表已购票或已预订。"
            ),
        }
        if task_name == "nearby_search":
            out["suggestions"] = [data]
        return out

    # 草案阶段：同样先待确认，确认后才写入草案。
    record = {
        "kind": "selection",
        "scope": "draft",
        "task": task_name,
        "candidate_id": cid,
        "candidate": data,
        "activity": activity,
        "summary": summary,
    }
    ctx.set_pending_action(record)
    _mark_selected(ctx, task_name, cid)
    fake_proposal = {
        "proposal_id": f"draft-sel-{uuid.uuid4().hex[:10]}",
        "preview_ref": "",
        "base_revision": None,
        "summary": summary,
    }
    return {
        "action": "plan.propose",
        "proposal": fake_proposal,
        "needs_confirm": True,
        "text": (
            f"已选中{index_text}{label}。已生成待确认提案：{summary}。"
            "确认前草案不变，回复“确认”后写入草案；加入行程只代表行程安排，不代表已购票或已预订。"
        ),
    }


def _proposal_error_text(code: str) -> str:
    if code in {"PROPOSAL_EXPIRED", "PROPOSAL_CLOSED", "PREVIEW_MISMATCH", "NOT_FOUND", "EVIDENCE_EXPIRED", "EVIDENCE_REFRESHED"}:
        return "路程证据或行程约束已经变化，这份选择提案已经失效，没有写入行程，请重新预览后再选择。"
    if code in {"PRECONDITION", "VERSION_CONFLICT"}:
        return "行程已有新版本，这份选择提案没有提交，请重新选择。"
    return "这次确认没有提交成功，行程保持原样，请再试一次。"


def _mark_selected(ctx: TravelContext, task_name: str, candidate_id: str) -> None:
    task = ctx.task(task_name)
    if not task or not candidate_id:
        return
    selected = [str(item) for item in (task.get("selected_ids") or [])]
    if candidate_id not in selected:
        selected.append(candidate_id)
    updated = dict(task)
    updated["selected_ids"] = selected
    context_save_task(ctx, task_name, updated, expected_version=task.get("version"))


def _confirm_selection(runtime, ctx: TravelContext, key: str) -> dict:
    record = ctx.pending_selection
    if not record:
        return {}
    summary = str(record.get("summary") or "加入行程")
    activity = record.get("activity") or {}
    if record.get("scope") == "trip" and ctx.trip_id:
        from app.services.pending_cards import drop_pending_proposal
        from app.services.plans import commit_decision

        pid = str(record.get("proposal_id") or "")
        base_rev = int(record.get("base_revision") or 0)
        preview_ref = str(record.get("preview_ref") or "")
        try:
            result = commit_decision(
                runtime,
                ctx.owner_id,
                uuid.UUID(pid),
                f"{key}-r13-accept",
                "accept",
                base_rev,
                preview_ref,
                f'"{base_rev}"',
            )
        except TripError as exc:
            if exc.code in {"VERSION_CONFLICT", "PRECONDITION", "PREVIEW_MISMATCH", "PROPOSAL_EXPIRED", "PROPOSAL_CLOSED", "EVIDENCE_EXPIRED", "EVIDENCE_REFRESHED"}:
                try:
                    drop_pending_proposal(runtime, ctx.owner_id, ctx.trip_id, pid)
                except Exception:
                    pass
                ctx.clear_pending_action()
            return {"action": "chat", "text": _proposal_error_text(exc.code)}
        try:
            drop_pending_proposal(runtime, ctx.owner_id, ctx.trip_id, pid)
        except Exception:
            pass
        ctx.clear_pending_action()
        return {
            "action": "plan.accept",
            "trip_id": str(ctx.trip_id),
            "revision": result.get("revision"),
            "text": f"已确认，{summary}，行程已经更新。加入行程只代表行程安排，不代表已购票或已预订。",
        }
    saved, error = _save_draft_with_activity(ctx, activity)
    if error:
        if error.startswith("当前还没有行程草案"):
            return {"action": "chat", "text": error}
        ctx.clear_pending_action()
        return {"action": "chat", "text": error}
    ctx.clear_pending_action()
    pending = read_pending_draft(runtime, ctx.owner_id, ctx.thread_id) if ctx.thread_id else None
    body = saved or pending or {}
    return {
        "action": "trip.draft",
        "trip_draft": body,
        "needs_confirm": True,
        "text": f"已确认，{summary}，已经写入草案。加入行程只代表行程安排，不代表已购票或已预订。",
    }


def _reject_selection(runtime, ctx: TravelContext, key: str) -> dict:
    record = ctx.pending_selection
    if not record:
        return {"action": "chat", "text": "现在没有待确认的选择，行程没有被改动。"}
    if record.get("scope") == "trip" and ctx.trip_id and record.get("proposal_id"):
        from app.services.pending_cards import drop_pending_proposal
        from app.services.plans import commit_decision

        pid = str(record.get("proposal_id"))
        try:
            commit_decision(
                runtime,
                ctx.owner_id,
                uuid.UUID(pid),
                f"{key}-r13-reject",
                "reject",
                int(record.get("base_revision") or 0),
                str(record.get("preview_ref") or ""),
                f'"{int(record.get("base_revision") or 0)}"',
            )
        except Exception:
            pass
        try:
            drop_pending_proposal(runtime, ctx.owner_id, ctx.trip_id, pid)
        except Exception:
            pass
    ctx.clear_pending_action()
    return {"action": "plan.dismiss", "text": "好，这次选择不加入行程，行程保持原样。"}


def _cancel_active(runtime, ctx: TravelContext) -> dict:
    if ctx.pending_selection:
        return _reject_selection(runtime, ctx, "")
    task_name = ctx.active_task
    task = ctx.task(task_name)
    if task:
        updated = dict(task)
        updated["pending_ask"] = ""
        context_save_task(ctx, task_name, updated, expected_version=task.get("version"))
        ContextManager.set_active_task(ctx, None)
    return {"action": "chat", "text": "好，这次操作先取消，行程没有被改动。"}


def _resolve_task_candidate(ctx: TravelContext, task_name: str, intent: dict) -> tuple[dict | None, str]:
    task = ctx.task(task_name)
    if not task:
        return None, "现在还没有可选的查询结果，请先查一下。"
    items = ordered_candidates(task)
    if not items:
        return None, "上次查询没有留下候选，请重新查询。"
    index = intent.get("index")
    model_hint = intent.get("source") == "model"
    if intent.get("candidate_id"):
        candidate, _err = resolve_candidate(task, candidate_id=str(intent["candidate_id"]))
        if candidate is not None:
            return candidate, ""
        if model_hint:
            return None, "没法在刚才的候选里定位到您说的那一项，请说出序号或名称。"
    if index is not None:
        try:
            idx = int(index)
        except (TypeError, ValueError):
            idx = -1
        if model_hint and idx < 1:
            return None, "没法定位到您说的那一项，请说出序号或名称。"
        if 1 <= idx <= len(items):
            return items[idx - 1], ""
        return None, f"上次只展示了 {len(items)} 个候选，没有第 {idx} 个。"
    name = str(intent.get("name") or "").strip()
    if name:
        candidate, err = resolve_candidate(task, name=name)
        if candidate is not None:
            return candidate, ""
        hit, _err = find_candidate_in_text(task, name)
        if hit is not None:
            return hit, ""
        if err == "ambiguous":
            return None, "有多个候选都匹配，能说第几个或者更具体的名称吗？"
        return None, "没在刚才的候选里找到这一项，请说序号或者准确名称。"
    hit, err = find_candidate_in_text(task, str(intent.get("raw") or ""))
    if hit is not None:
        return hit, ""
    if err == "ambiguous":
        return None, "有多个候选都匹配，能说第几个或者更具体的名称吗？"
    if intent.get("recent"):
        selected = task.get("selected_ids") or []
        if selected:
            cand, _ = resolve_candidate(task, candidate_id=str(selected[-1]))
            if cand is not None:
                return cand, ""
        if len(items) == 1:
            return items[0], ""
        return None, "您说的是哪一趟/哪一家？可以回复序号，例如“第 1 个”。"
    if len(items) == 1:
        return items[0], ""
    selected = task.get("selected_ids") or []
    if len(selected) == 1:
        cand, _ = resolve_candidate(task, candidate_id=str(selected[0]))
        if cand is not None:
            return cand, ""
    return None, "您指的是哪一个？可以回复序号，例如“第 1 个”。"


def _handle_select(runtime, ctx: TravelContext, spoken: str, key: str, intent: dict) -> dict:
    task_name = intent.get("task") or ctx.active_task
    if not task_name or task_name not in ctx.tasks:
        label = "酒店" if task_name == "hotel_search" else "车次" if task_name == "train_search" else "推荐结果"
        return {
            "action": "ask",
            "text": f"现在还没有可选的{label}结果。先告诉我城市和日期，我查到候选后再选第几个。",
            "reason": "clarify",
        }
    candidate, err = _resolve_task_candidate(ctx, task_name, intent)
    if candidate is None:
        return {"action": "ask", "text": err or "您指的是哪一个？请说出序号或名称。", "reason": "clarify"}
    _task, fresh, error = _ensure_fresh(runtime, ctx, task_name, candidate, key)
    if error:
        return {"action": "ask", "text": error, "reason": "stale_candidate"}
    return _create_selection_proposal(runtime, ctx, spoken, key, task_name, fresh)


def _search_payload(task_name: str, task: dict, items: list[dict]) -> dict:
    conditions = task.get("conditions") or {}
    params = conditions.get("params") or {}
    if task_name == "train_search":
        return {
            "status": conditions.get("status") or "ok",
            "from": params.get("departureCityName"),
            "to": params.get("arrivalCityName"),
            "date": params.get("departureDate"),
            "items": [_candidate_data(item) for item in items],
            "warnings": conditions.get("warnings") or [],
        }
    return {
        "status": conditions.get("status") or "ok",
        "city": params.get("cityName"),
        "checkIn": params.get("checkIn"),
        "checkOut": params.get("checkOut"),
        "detail": False,
        "items": [_candidate_data(item) for item in items],
        "warnings": conditions.get("warnings") or [],
    }


def _nearby_payload(task: dict, items: list[dict] | None = None) -> dict:
    conditions = task.get("conditions") or {}
    shown = items if items is not None else ordered_candidates(task)[: max(1, len(task.get("displayed_ids") or []))]
    return {
        "status": "ok",
        "city": conditions.get("city"),
        "center": conditions.get("center"),
        "radius": conditions.get("radius_m"),
        "category": conditions.get("category") or "",
        "items": [_candidate_data(item) for item in shown],
        "warnings": [],
        "query_id": task.get("query_id"),
        "cursor": task.get("cursor"),
    }


def _handle_more(runtime, ctx: TravelContext, task_name: str, intent: dict) -> dict:
    task = ctx.task(task_name)
    if not task:
        return {}
    if task_name in {"train_search", "hotel_search"} and _realtime_expired(task, runtime) and (task.get("conditions") or {}).get("params"):
        params = dict((task.get("conditions") or {}).get("params") or {})
        try:
            from app.tools.gateway import lookup

            operation = "train" if task_name == "train_search" else "hotel"
            result = lookup(runtime, ctx.owner_id, {"operation": operation, "params": params}, f"{key}-r13-more-{uuid.uuid4().hex[:8]}")
            if task_name == "train_search":
                new_task, _ = _rebuild_train_task(task, result)
            else:
                new_task, _ = _rebuild_hotel_task(task, result)
            saved = context_save_task(ctx, task_name, new_task, expected_version=task.get("version"))
            if saved is None:
                return {"action": "ask", "text": "候选刚被其他操作更新了，请再说一次。", "reason": "conflict"}
            task = saved
        except Exception:
            return {"action": "chat", "text": "实时结果已经过期，重新查询暂时没有成功，请再试一次。"}
    items = ordered_candidates(task)
    displayed = [str(item) for item in (task.get("displayed_ids") or [])]
    page_size = 3 if task_name == "nearby_search" else int(task.get("page_size") or 6)
    remaining = [item for item in items if str(item.get("candidate_id")) not in set(displayed)]
    if not remaining:
        return {
            "action": "chat",
            "text": "目前符合条件的候选就这些了，没有更多了。可以换个范围、换个类别，或者重新查一次。",
            "suggestions": [],
        }
    batch = remaining[:page_size]
    batch_ids = [str(item.get("candidate_id")) for item in batch]
    updated = dict(task)
    updated["displayed_ids"] = displayed + [cid for cid in batch_ids if cid not in displayed]
    rest_ids = [str(item.get("candidate_id")) for item in items if str(item.get("candidate_id")) not in set(updated["displayed_ids"])]
    updated["display_order"] = batch_ids + rest_ids
    updated["cursor"] = len(updated["displayed_ids"])
    saved = context_save_task(ctx, task_name, updated, expected_version=task.get("version"))
    if saved is None:
        return {"action": "ask", "text": "候选刚被其他操作更新了，请再说一次。", "reason": "conflict"}
    if task_name == "nearby_search":
        offset = max(0, len(displayed))
        raw_batch = [_nearby_more_suggestion(item, offset + idx) for idx, item in enumerate(batch)]
        stored_rows, replace_target = _store_nearby_suggestions(ctx, raw_batch)
        batch = stored_rows or raw_batch
        text = _format_task_items(task_name, batch, "继续为你推荐：") + "\n这些只是建议，还没有写入行程。"
        if replace_target:
            text = (
                f"想替换第{int(replace_target.get('day') or 1)}天的「{str(replace_target.get('name') or '')}」，"
                "勾选想换上的地点，点“替换所选”会先生成改动预览，确认后才会写进正式行程。\n" + text
            )
        return {
            "action": "nearby.more",
            "suggestions": batch,
            "replace_target": replace_target,
            "nearby": _nearby_payload(saved, raw_batch),
            "text": text,
        }
    text = _format_task_items(task_name, batch, f"继续展示{('车次' if task_name == 'train_search' else '酒店')}：")
    key_name = "train" if task_name == "train_search" else "hotel"
    return {
        "action": f"{key_name}.query",
        key_name: _search_payload(task_name, saved, batch),
        "text": text + "\n只读查询，不代订；加入行程也不代表已购票或已预订。",
    }


def _handle_refine(runtime, ctx: TravelContext, spoken: str, key: str, intent: dict) -> dict:
    task_name = intent.get("task") or ctx.active_task
    if not task_name or task_name not in ctx.tasks:
        return {}
    task = ctx.task(task_name)
    filters = intent.get("filters") or {}
    if task_name == "nearby_search":
        return _handle_nearby(runtime, ctx, spoken, key, intent)
    if not filters and task_name in {"train_search", "hotel_search"}:
        return _handle_more(runtime, ctx, task_name, intent)
    items = ordered_candidates(task)
    sort = str(filters.get("sort") or "")
    if sort in {"cheap", "expensive"}:
        def price_key(item):
            data = _candidate_data(item)
            if task_name == "train_search":
                value = data.get("lowest_price_fen")
            else:
                value = data.get("total_fen") if isinstance(data.get("total_fen"), int) else data.get("start_price_fen")
            return (0 if isinstance(value, (int, float)) else 1, value if isinstance(value, (int, float)) else 0)

        ordered = sorted(items, key=price_key, reverse=(sort == "expensive"))
        ordered_ids = [str(item.get("candidate_id")) for item in ordered]
        updated = dict(task)
        updated["conditions"] = {**(task.get("conditions") or {}), "sort": sort}
        updated["query_id"] = f"q-{uuid.uuid4().hex[:12]}"
        updated["display_order"] = ordered_ids
        updated["displayed_ids"] = ordered_ids[: int(task.get("page_size") or 6)]
        updated["cursor"] = len(updated["displayed_ids"])
        saved = context_save_task(ctx, task_name, updated, expected_version=task.get("version"))
        if saved is None:
            return {"action": "ask", "text": "候选刚被其他操作更新了，请再说一次。", "reason": "conflict"}
        first_batch = ordered[: int(task.get("page_size") or 6)]
        label = "从低到高" if sort == "cheap" else "从高到低"
        head = f"已按价格{label}重新排序：" + ("目前只有这一项。" if len(ordered) == 1 else "")
        key_name = "train" if task_name == "train_search" else "hotel"
        return {
            "action": f"{key_name}.query",
            key_name: _search_payload(task_name, saved, first_batch),
            "text": _format_task_items(task_name, first_batch, head) + "\n价格口径以列表展示为准；加入行程不代表已购票或已预订。",
        }
    return _handle_more(runtime, ctx, task_name, intent)


def _handle_detail(runtime, ctx: TravelContext, spoken: str, key: str, intent: dict) -> dict:
    task_name = intent.get("task") or ctx.active_task
    if not task_name or task_name not in ctx.tasks:
        return {}
    candidate, err = _resolve_task_candidate(ctx, task_name, {**intent, "action": "detail"})
    if candidate is None:
        return {"action": "ask", "text": err or "想看哪一个的详情？请说出序号或名称。", "reason": "clarify"}
    data = _candidate_data(candidate)
    if task_name == "train_search":
        label = _candidate_label("train_search", data)
        return {
            "action": "train.detail",
            "train": {"status": "ok", "detail": True, "item": data},
            "text": (
                f"车次详情：{label}。列表最低价不是具体席别成交价，余票和席别需要在详情里核实；"
                "现在没有可确认的余票或席别信息，不会编造，也不会代为下单。"
            ),
        }
    if task_name == "hotel_search":
        from app.services.hotel_chat import _format_result

        conditions = task.get("conditions") or {}
        params = dict(conditions.get("params") or {})
        detail_params = {"checkIn": params.get("checkIn"), "checkOut": params.get("checkOut")}
        if data.get("hotel_id"):
            detail_params["hotelId"] = str(data.get("hotel_id"))
        elif data.get("name"):
            detail_params["hotelName"] = str(data.get("name"))
        if not detail_params.get("checkIn") or not detail_params.get("checkOut"):
            return {"action": "ask", "text": "还缺入住和退房日期，暂时查不了房型详情。", "reason": "clarify"}
        try:
            from app.tools.gateway import lookup

            result = lookup(runtime, ctx.owner_id, {"operation": "hotel", "params": detail_params}, f"{key}-r13-hdetail-{uuid.uuid4().hex[:8]}")
        except Exception as exc:
            return {"action": "hotel.detail", "hotel": {"status": "error", **detail_params}, "text": f"房型详情暂时查不到（{getattr(exc, 'code', 'ERROR')}），没有改动行程。"}
        if params.get("cityName"):
            result = {**result, "query_scope": {**(result.get("query_scope") or {}), "cityName": str(params.get("cityName"))}}
        return {
            "action": "hotel.detail",
            "hotel": {"status": str(result.get("status") or ""), "detail": True, "items": result.get("items") or [], "hotelId": detail_params.get("hotelId")},
            "text": _format_result(result, detail=True),
        }
    name = str(data.get("name") or "地点")
    pieces = [f"{name} 的详情："]
    if data.get("address"):
        pieces.append(f"地址：{data['address']}")
    if data.get("open_hours"):
        pieces.append(f"开放时间：{data['open_hours']}")
    if data.get("reason"):
        pieces.append(f"推荐理由：{data['reason']}")
    if isinstance(data.get("origin_distance_m"), int):
        pieces.append(f"距出发点约 {data['origin_distance_m']} 米")
    if not data.get("open_hours"):
        pieces.append("营业时间等详情暂时没有拿到，不能凭空编造。")
    return {"action": "amap.detail", "amap": {"status": "ok", "name": name, "detail": True, "item": data}, "text": "；".join(pieces)}


# ---------- 附近推荐流程 ----------


def _nearby_conditions_from_text(text: str, ctx: TravelContext, base: dict | None = None) -> dict:
    base = dict(base or {})
    city = str(base.get("city") or ctx.city or "").strip()
    if not city:
        try:
            from app.services.amap_chat import _extract_city

            city = _extract_city(text, "") or ""
        except Exception:
            city = ""
    center = _extract_center(text, city) or str(base.get("center") or "").strip()
    radius = parse_radius_m(text)
    if radius is None:
        radius = base.get("radius_m")
    category = _parse_category(text)
    if not category:
        category = str(base.get("category") or "").strip()
    interests: list[str] = []
    try:
        from app.services.itinerary_planner import extract_interests

        interests = extract_interests(text, city)
    except Exception:
        interests = []
    if not interests:
        interests = list(base.get("interests") or [])
    if not interests and not category:
        pref_interest = ctx.preference_value("interest")
        if pref_interest:
            interests = [pref_interest]
    return {
        "city": city,
        "center": center,
        "radius_m": int(radius) if radius else None,
        "category": category or "",
        "interests": interests,
    }


def _nearby_ask_text(conditions: dict, missing: list[str]) -> str:
    city = str(conditions.get("city") or "")
    prefix = f"在{city}" if city else ""
    if "center" in missing and "radius" in missing:
        return f"想推荐{prefix}哪个位置附近的景点？大概多大范围，比如 500 米内或者步行 10 分钟以内？"
    if "center" in missing:
        return f"想在{prefix}哪个位置附近找？告诉我就行，比如某个景点、酒店或公园门口。"
    return "想找多大范围？可以说“500 米内”或者“步行 10 分钟以内”。"


def _nearby_reset_on_condition_change(old: dict | None, new_conditions: dict, text: str) -> bool:
    if not old:
        return True
    old_conditions = old.get("conditions") or {}
    for key in ("city", "center", "category"):
        if str(old_conditions.get(key) or "") != str(new_conditions.get(key) or ""):
            return True
    if int(old_conditions.get("radius_m") or 0) != int(new_conditions.get("radius_m") or 0):
        return True
    if list(old_conditions.get("interests") or []) != list(new_conditions.get("interests") or []):
        return True
    return bool(re.search(r"(重新|再查|换个范围|扩大|缩小|近一点|远一点|换个类别|换成)", text))


def _store_nearby_suggestions(ctx: TravelContext, items: list[dict]) -> tuple[list[dict], dict | None]:
    rows = []
    for item in items:
        data = _candidate_data(item)
        name = str(data.get("name") or "").strip()
        if not name:
            continue
        row = {"name": name, "place": str(data.get("place") or name).strip()}
        for key in ("day", "start", "end", "reason", "address", "location", "indoor", "from_origin", "origin_distance_m"):
            if data.get(key) not in (None, ""):
                row[key] = data[key]
        rows.append(row)
    if not rows:
        return rows, None
    replace_target = None
    try:
        from app.services.pending_cards import read_pending
        from app.services.trip_chat import _save_suggestions, normalize_replace_suggestions

        if ctx.trip_id:
            pending = read_pending(ctx.runtime, ctx.owner_id, ctx.trip_id) or {}
            current_target = pending.get("replace_target") if isinstance(pending.get("replace_target"), dict) else None
            if current_target and current_target.get("name"):
                replace_target = current_target
                rows = normalize_replace_suggestions(rows, replace_target)
            _save_suggestions(ctx.runtime, ctx.owner_id, ctx.trip_id, rows, replace_target=replace_target)
    except Exception:
        pass
    if not ctx.trip_id and ctx.thread_id:
        try:
            pending = read_pending_draft(ctx.runtime, ctx.owner_id, ctx.thread_id)
            if pending is not None:
                pending = dict(pending)
                pending["suggested"] = rows
                save_pending_draft(ctx.runtime, ctx.owner_id, ctx.thread_id, pending)
        except Exception:
            pass
    return rows, replace_target


def _nearby_more_suggestion(row: dict, offset: int) -> dict:
    data = dict(row)
    if not data.get("start"):
        total = 9 * 60 + 30 + 90 * offset
        data["start"] = f"{(total // 60) % 24:02d}:{total % 60:02d}"
    start_text = str(data.get("start") or "09:30")
    end_text = str(data.get("end") or "")
    if not end_text or end_text <= start_text:
        try:
            hour, minute = start_text.split(":", 1)
            end_min = min(23 * 60 + 59, int(hour) * 60 + int(minute) + 90)
            data["end"] = f"{end_min // 60:02d}:{end_min % 60:02d}"
        except (TypeError, ValueError):
            data["end"] = start_text
    return data


def _execute_nearby_search(runtime, ctx: TravelContext, spoken: str, key: str, conditions: dict, previous_task: dict | None = None) -> dict:
    from app.services.itinerary_planner import extract_day_hint, plan_itinerary_from_location

    city = str(conditions.get("city") or "").strip()
    center = str(conditions.get("center") or "").strip()
    radius = int(conditions.get("radius_m") or 0)
    interests = [str(item) for item in (conditions.get("interests") or []) if str(item)]
    category = str(conditions.get("category") or "").strip()
    if category and category not in interests:
        search_interests = [category] + [item for item in interests if item != category]
    else:
        search_interests = interests
    existing_names = active_activity_names(ctx)
    existing_names = list(dict.fromkeys(existing_names + [str(item) for item in (conditions.get("exclude_names") or [])]))
    day_hint = extract_day_hint(spoken) or conditions.get("day")
    query_id = f"q-{uuid.uuid4().hex[:12]}"
    planned = plan_itinerary_from_location(
        runtime,
        ctx.owner_id,
        city=city,
        origin=center,
        dates=ctx.dates,
        days=ctx.days,
        day=day_hint,
        existing_names=existing_names,
        interests=search_interests,
        radius_m=radius,
        max_spots=3,
        key=f"{key}-r13near-{uuid.uuid4().hex[:6]}",
        trip_id=uuid.UUID(str(ctx.trip_id)) if ctx.trip_id else None,
        allow_city_fallback=(getattr(runtime, "profile", "fixture") != "live"),
    )
    status = str(planned.get("status") or "")
    if status == "origin_not_found":
        return {"action": "nearby.ask", "text": str(planned.get("text") or "没有定位到这个位置，可以换个更具体的地点名。"), "reason": "clarify"}
    suggestions = [dict(item) for item in (planned.get("suggestions") or []) if isinstance(item, dict) and item.get("name")]
    pool = [dict(item) for item in (planned.get("pool") or []) if isinstance(item, dict) and item.get("name")]
    if not pool and suggestions:
        pool = suggestions
    seen_ids: set[str] = set()
    candidates: list[dict] = []
    for item in pool:
        data = dict(item)
        cid = str(data.get("candidate_id") or f"nearby:{_normalize_place(str(data.get('name') or ''))}")
        if not cid or cid in seen_ids:
            continue
        data["candidate_id"] = cid
        seen_ids.add(cid)
        candidates.append(data)
    batch_ids: list[str] = []
    for item in suggestions:
        data = dict(item)
        cid = str(data.get("candidate_id") or f"nearby:{_normalize_place(str(data.get('name') or ''))}")
        if cid not in seen_ids:
            data["candidate_id"] = cid
            candidates.append(data)
            seen_ids.add(cid)
        if cid not in batch_ids:
            batch_ids.append(cid)
    if not candidates:
        empty_task = {
            "query_id": query_id,
            "conditions": {**conditions, "day": day_hint},
            "candidates": [],
            "display_order": [],
            "displayed_ids": [],
            "selected_ids": [],
            "cursor": 0,
            "pending_ask": "",
            "page_size": 3,
        }
        saved = ContextManager.save_task(ctx, "nearby_search", empty_task)
        return {
            "action": "nearby.empty",
            "suggestions": [],
            "nearby": _nearby_payload(saved or empty_task, []),
            "text": str(planned.get("text") or "附近暂时没有找到合适的地点，可以扩大范围或换个类别。"),
        }
    if not batch_ids:
        batch_ids = [str(item["candidate_id"]) for item in candidates[:3]]
    rest_ids = [str(item["candidate_id"]) for item in candidates if str(item["candidate_id"]) not in set(batch_ids)]
    task = {
        "query_id": query_id,
        "conditions": {**conditions, "day": day_hint},
        "candidates": candidates,
        "display_order": batch_ids + rest_ids,
        "displayed_ids": batch_ids,
        "selected_ids": [],
        "cursor": len(batch_ids),
        "pending_ask": "",
        "page_size": 3,
    }
    saved = ContextManager.save_task(ctx, "nearby_search", task)
    if saved is None:
        return {"action": "ask", "text": "推荐状态刚被其他操作更新了，请再说一次。", "reason": "conflict"}
    raw_batch_items = [item for item in ordered_candidates(saved) if str(item.get("candidate_id")) in set(batch_ids)]
    stored_rows, replace_target = _store_nearby_suggestions(ctx, raw_batch_items)
    batch_items = stored_rows or raw_batch_items
    text = str(planned.get("text") or "")
    if not text:
        text = _format_task_items("nearby_search", batch_items, f"{center}附近约 {radius} 米的推荐：")
    prefix = f"按{center}附近约 {radius} 米范围查找。\n"
    if prefix not in text:
        text = prefix + text
    if replace_target:
        text = (
            f"想替换第{int(replace_target.get('day') or 1)}天的「{str(replace_target.get('name') or '')}」，"
            "勾选想换上的地点，点“替换所选”会先生成改动预览，确认后才会写进正式行程。\n" + text
        )
    return {
        "action": "nearby.recommend",
        "suggestions": batch_items,
        "replace_target": replace_target,
        "plan_days": planned.get("days") or [],
        "nearby": _nearby_payload(saved, raw_batch_items),
        "text": text,
    }


def _handle_nearby(runtime, ctx: TravelContext, spoken: str, key: str, intent: dict | None = None) -> dict:
    intent = intent or {}
    action = intent.get("action") or "search"
    task = ctx.task("nearby_search")

    if action == "nearby_answer" and task:
        base = task.get("conditions") or {}
        conditions = _nearby_conditions_from_text(spoken, ctx, base=base)
        for key_name in ("city", "center", "radius_m", "category", "interests"):
            if conditions.get(key_name) in (None, "", []) and base.get(key_name) not in (None, "", []):
                conditions[key_name] = base.get(key_name)
        missing = []
        if not str(conditions.get("center") or "").strip():
            missing.append("center")
        if not conditions.get("radius_m"):
            missing.append("radius")
        if missing:
            updated = dict(task)
            updated["conditions"] = {**base, **conditions}
            updated["pending_ask"] = ",".join(missing)
            context_save_task(ctx, "nearby_search", updated, expected_version=task.get("version"))
            return {"action": "nearby.ask", "ask": "ask:nearby_range", "text": _nearby_ask_text(conditions, missing), "nearby": _nearby_payload(updated, [])}
        return _execute_nearby_search(runtime, ctx, spoken, key, conditions, previous_task=task)

    if action == "more" and task:
        return _handle_more(runtime, ctx, "nearby_search", intent)
    if action == "detail" and task:
        return _handle_detail(runtime, ctx, spoken, key, intent)
    if action == "select" and task:
        return _handle_select(runtime, ctx, spoken, key, {**intent, "task": "nearby_search"})
    if action == "cancel":
        return _cancel_active(runtime, ctx)

    if action == "refine" and task:
        base = task.get("conditions") or {}
        conditions = _nearby_conditions_from_text(spoken, ctx, base=base)
        filters = intent.get("filters") or {}
        if filters.get("radius_m"):
            conditions["radius_m"] = int(filters["radius_m"])
        if filters.get("category"):
            conditions["category"] = str(filters["category"])
        reset = _nearby_reset_on_condition_change(task, {**base, **conditions}, spoken)
        if not reset:
            conditions["exclude_names"] = [
                str(item.get("name") or "")
                for item in ordered_candidates(task)
                if str(item.get("candidate_id")) in set(task.get("displayed_ids") or [])
            ]
        missing = []
        if not str(conditions.get("center") or "").strip():
            missing.append("center")
        if not conditions.get("radius_m"):
            missing.append("radius")
        if missing:
            updated = dict(task)
            updated["conditions"] = {**base, **conditions}
            updated["pending_ask"] = ",".join(missing)
            updated["candidates"] = []
            updated["display_order"] = []
            updated["displayed_ids"] = []
            updated["cursor"] = 0
            updated["query_id"] = f"q-{uuid.uuid4().hex[:12]}"
            context_save_task(ctx, "nearby_search", updated, expected_version=task.get("version"))
            return {"action": "nearby.ask", "ask": "ask:nearby_range", "text": _nearby_ask_text(conditions, missing), "nearby": _nearby_payload(updated, [])}
        return _execute_nearby_search(runtime, ctx, spoken, key, conditions, previous_task=task)

    conditions = _nearby_conditions_from_text(spoken, ctx, base=None)
    if intent.get("filters"):
        if intent["filters"].get("center"):
            conditions["center"] = str(intent["filters"]["center"])
        if intent["filters"].get("radius_m"):
            conditions["radius_m"] = int(intent["filters"]["radius_m"])
    if not conditions.get("radius_m"):
        pref_walk = ctx.preference_value("walk_max_min")
        if pref_walk and re.search(r"\d", pref_walk):
            try:
                conditions["radius_m"] = max(300, min(5000, int(float(pref_walk)) * 80))
            except ValueError:
                pass
    missing = []
    if not str(conditions.get("center") or "").strip():
        missing.append("center")
    if not conditions.get("radius_m"):
        missing.append("radius")
    if missing:
        task_state = {
            "query_id": f"q-{uuid.uuid4().hex[:12]}",
            "conditions": conditions,
            "candidates": [],
            "display_order": [],
            "displayed_ids": [],
            "selected_ids": [],
            "cursor": 0,
            "pending_ask": ",".join(missing),
            "page_size": 3,
        }
        expected = (task or {}).get("version") if task else None
        saved = ContextManager.save_task(ctx, "nearby_search", task_state, expected_version=expected)
        if saved is None:
            return {"action": "ask", "text": "推荐状态刚被其他操作更新了，请再说一次。", "reason": "conflict"}
        return {
            "action": "nearby.ask",
            "ask": "ask:nearby_range",
            "nearby": _nearby_payload(saved, []),
            "text": _nearby_ask_text(conditions, missing),
        }
    if not conditions.get("city"):
        return {"action": "ask", "text": "想查哪座城市附近？告诉我就好。", "reason": "clarify"}
    return _execute_nearby_search(runtime, ctx, spoken, key, conditions, previous_task=task)


def execute_select_structured(
    runtime,
    ctx: TravelContext,
    spoken: str,
    key: str,
    *,
    task_name: str | None = None,
    index: int | None = None,
    name: str = "",
    candidate_id: str = "",
) -> dict:
    """作用：结构化候选选择入口。模型工具入口与规则入口最终都走同一套候选校验与提案服务。
    输入：runtime、ctx、spoken、key、可选的 task_name/index/name/candidate_id。
    输出：统一动作结果。
    """
    resolved_task = task_name or ctx.active_task
    intent = {"action": "select", "task": resolved_task, "source": "tool", "raw": spoken}
    if index is not None:
        intent["index"] = int(index)
    if candidate_id:
        intent["candidate_id"] = str(candidate_id)
    elif name:
        intent["name"] = str(name)
    return _handle_select(runtime, ctx, spoken, key, intent)


def execute_more_structured(runtime, ctx: TravelContext, key: str, *, task_name: str | None = None) -> dict:
    """作用：结构化续推/分页入口，按工作记忆游标返回下一批候选，不重复查询或重复展示。"""
    resolved_task = task_name or ctx.active_task
    if not resolved_task or resolved_task not in ctx.tasks:
        return {"action": "ask", "text": "现在还没有可继续查看的查询结果，先查一下火车、酒店或附近的推荐。", "reason": "clarify"}
    return _handle_more(runtime, ctx, resolved_task, {})


def execute_refine_structured(
    runtime,
    ctx: TravelContext,
    spoken: str,
    key: str,
    *,
    task_name: str | None = None,
    filters: dict | None = None,
) -> dict:
    """作用：结构化改条件入口（排序、范围、类别、关键词），不依赖中文句子重新解析。"""
    resolved_task = task_name or ctx.active_task
    if not resolved_task or resolved_task not in ctx.tasks:
        return {"action": "ask", "text": "现在还没有可调整的查询结果，先查一下火车、酒店或附近的推荐。", "reason": "clarify"}
    intent = {"action": "refine", "task": resolved_task, "filters": dict(filters or {}), "source": "tool", "raw": spoken}
    if resolved_task == "nearby_search":
        return _handle_nearby(runtime, ctx, spoken, key, intent)
    return _handle_refine(runtime, ctx, spoken, key, intent)


def execute_nearby_structured(
    runtime,
    ctx: TravelContext,
    spoken: str,
    key: str,
    *,
    center: str = "",
    radius_m: int | None = None,
    category: str = "",
    city: str = "",
    interests: list[str] | None = None,
    day=None,
) -> dict:
    """作用：结构化附近推荐入口。条件不足时先返回范围/位置追问；齐备后保存候选池供分页。
    输入：runtime、ctx、spoken、key 以及结构化条件。
    输出：nearby.ask / nearby.recommend / nearby.empty 等统一结果。
    """
    base_city = str(city or ctx.city or "").strip()
    conditions = {
        "city": base_city,
        "center": str(center or "").strip(),
        "radius_m": int(radius_m) if radius_m else None,
        "category": str(category or "").strip(),
        "interests": [str(item) for item in (interests or []) if str(item).strip()],
    }
    if not conditions["interests"] and not conditions["category"]:
        pref_interest = ctx.preference_value("interest")
        if pref_interest:
            conditions["interests"] = [pref_interest]
    if not conditions["radius_m"]:
        pref_walk = ctx.preference_value("walk_max_min")
        if pref_walk and re.search(r"\d", pref_walk):
            try:
                conditions["radius_m"] = max(300, min(5000, int(float(pref_walk)) * 80))
            except ValueError:
                pass
    if day is not None:
        conditions["day"] = day
    task = ctx.task("nearby_search")
    missing: list[str] = []
    if not conditions["center"]:
        missing.append("center")
    if not conditions["radius_m"]:
        missing.append("radius")
    if missing:
        task_state = {
            "query_id": f"q-{uuid.uuid4().hex[:12]}",
            "conditions": conditions,
            "candidates": [],
            "display_order": [],
            "displayed_ids": [],
            "selected_ids": [],
            "cursor": 0,
            "pending_ask": ",".join(missing),
            "page_size": 3,
        }
        expected = (task or {}).get("version") if task else None
        saved = ContextManager.save_task(ctx, "nearby_search", task_state, expected_version=expected)
        if saved is None:
            return {"action": "ask", "text": "推荐状态刚被其他操作更新了，请再说一次。", "reason": "conflict"}
        return {
            "action": "nearby.ask",
            "ask": "ask:nearby_range",
            "nearby": _nearby_payload(saved, []),
            "text": _nearby_ask_text(conditions, missing),
        }
    if not base_city:
        return {"action": "ask", "text": "想查哪座城市附近？告诉我就好。", "reason": "clarify"}
    return _execute_nearby_search(runtime, ctx, spoken, key, conditions, previous_task=task)


def execute_confirm_selection(runtime, ctx: TravelContext, key: str) -> dict:
    """作用：结构化确认待确认选择入口，确认后才写入行程或草案。"""
    return _confirm_selection(runtime, ctx, key)


def execute_reject_selection(runtime, ctx: TravelContext, key: str) -> dict:
    """作用：结构化拒绝待确认选择入口，行程与草案保持原样。"""
    return _reject_selection(runtime, ctx, key)


def execute_cancel_structured(runtime, ctx: TravelContext) -> dict:
    """作用：结构化取消当前操作入口（不删除正式数据）。"""
    return _cancel_active(runtime, ctx)


def handle_action(runtime, ctx: TravelContext, spoken: str, key: str, model_hint: dict | None = None) -> dict:
    """作用：解析并执行一轮动作；无动作或非业务动作时返回空字典交回原搜索流程。
    输入：runtime、ctx、spoken、key、可选模型动作提议。
    输出：动作结果字典；未命中为空。
    """
    intent = detect_action(spoken, ctx, model_hint=model_hint)
    if not intent:
        return {}
    action = str(intent.get("action") or "")
    if action == "search":
        if intent.get("task") == "nearby_search":
            return _handle_nearby(runtime, ctx, spoken, key, intent)
        return {}
    if action == "nearby_answer":
        return _handle_nearby(runtime, ctx, spoken, key, intent)
    if action == "confirm":
        if ctx.pending_selection:
            return _confirm_selection(runtime, ctx, key)
        return {}
    if action == "reject":
        if ctx.pending_selection:
            return _reject_selection(runtime, ctx, key)
        return {}
    if action == "cancel":
        return _cancel_active(runtime, ctx)
    task_name = intent.get("task") or ctx.active_task
    if action == "select":
        return _handle_select(runtime, ctx, spoken, key, intent)
    if task_name == "nearby_search":
        return _handle_nearby(runtime, ctx, spoken, key, intent)
    if action == "more":
        return _handle_more(runtime, ctx, task_name, intent) if task_name else {}
    if action == "detail":
        return _handle_detail(runtime, ctx, spoken, key, intent)
    if action == "refine":
        return _handle_refine(runtime, ctx, spoken, key, intent)
    if action == "replace":
        return _handle_select(runtime, ctx, spoken, key, {**intent, "action": "select"})
    return {}


def is_action_utterance(spoken: str, ctx: TravelContext, model_hint: dict | None = None) -> bool:
    """作用：供编排层判断是否需要跳过模型路由，保持确定性动作不消耗模型额度。"""
    intent = detect_action(spoken, ctx, model_hint=model_hint)
    if not intent:
        return False
    if intent.get("action") == "search" and intent.get("task") != "nearby_search":
        return False
    return True
