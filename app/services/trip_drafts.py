"""空账号行程草案。确认前不写正式旅行和计划。"""
import json
import re
import uuid
from datetime import date, timedelta

from sqlalchemy import text

from app.services.cache import redis_ready
from app.services.plan_time import clock_minutes
from app.services.plans import save_initial_plan
from app.services.trips import TripError, bind_user, create_trip

DRAFT_TTL = 86400


def looks_like_create(spoken: str) -> bool:
    """作用：判断这句话是在新建一趟行程。提到地名或河名不算。
    输入：spoken。
    输出：是否像新建。
    """
    text = spoken or ""  # 空句子按普通聊天处理
    if re.search(r"(火车|高铁|动车|列车|车次|火车票|酒店|住宿|宾馆|民宿|客栈|旅馆)", text) and not re.search(
        r"(新建.{0,3}(?:行程|旅行)|创建.{0,3}(?:行程|旅行)|玩[一两二三四五六七八九十\d]+天|(?:去|到).{1,8}(?:玩|旅游|旅行|逛逛))", text
    ):  # 查车次和酒店是只读查询，不进入新建行程；明确在规划行程时仍按建行程处理
        return False  # 交给火车或酒店查询处理
    if re.search(
        r"(天气|气温|温度|预报|附近|周边|步行|走路|走过去|怎么去|怎么走|在哪里|在哪|地址|位置|详情|营业时间|搜一下|找一下)",
        text,
    ) and not re.search(
        r"(新建.{0,3}(?:行程|旅行)|创建.{0,3}(?:行程|旅行)|玩[一两二三四五六七八九十\d]+天|(?:去|到).{1,8}(?:玩|旅游|旅行|逛逛))", text
    ):  # 查天气、地点、周边和步行是只读查询，不进入新建行程
        return False
    if re.search(r"(改到|挪到|往后挪|往后推|推迟|延后|记下|做本手账|做成|手账素材)", text):  # 这些词说明在改已有行程或写手账
        return False  # 不进入新建行程流程
    if re.search(
        r"(新建.{0,3}(?:行程|旅行)|创建.{0,3}(?:行程|旅行)|建[一个条趟]?.{0,2}(?:行程|旅行)|"
        r"安排一趟|安排.{0,6}(?:行程|旅行)|做.{0,4}(?:行程|旅行)|规划.{0,4}(?:行程|旅行)|"
        r"玩[一两二三四五六七八九十\d]+天|逛(?:上海|杭州|苏州|北京|南京|成都|重庆|广州|深圳|西安|厦门|青岛|武汉|长沙|昆明|大理|丽江|三亚|桂林)|"
        r"(?:去|到).{1,8}(?:玩|旅游|旅行|逛逛)|想.{0,6}(?:去|到).{1,8}(?:玩|旅游|旅行|逛逛)|"
        r"预算一共|两个人.{0,12}预算|两个人.{0,16}(?:花|预算)|总共花|先给我看看安排)",
        text,
    ):
        return True  # 明确在建行程或补建行程意图
    if _find_city(text) and re.search(r"(去|到|玩|逛|旅游|旅行|行程|安排|待.{0,2}天|周末|假期)", text):  # 同时提到城市和旅行意图
        return True  # 进入对话建行程追问
    return False  # 普通聊天不进入建行程流程


def parse_fields(runtime, spoken: str, slot: str | None = None) -> dict:
    """作用：从一句原话里只抽出已经提到的建行程字段，不改写已有内容。
    输入：runtime 为运行期；spoken 为一句用户原话；slot 为上一轮正在追问的字段，可为空。
    输出：只包含已识别字段的字典，字段可以是 city、dates、days、party_size、budget_fen、activities。
    """
    from app.agents.companion.service import now_of  # 复用可替换的测试时钟

    text = spoken or ""  # 空句子没有可抽的字段
    now = now_of(runtime)  # 业务日期用上海时区或测试冻结时钟
    today = now.date()  # 只取日期部分
    fields: dict = {}  # 收集已经识别到的字段
    city = _find_city(text)  # 先识别常见城市名
    if not city and slot == "city":  # 用户只回了城市名时按整句接收
        cleaned = _bare_city_answer(text)  # 只有像裸城市回答时才接收，避免把“我想新建一趟行程”当城市
        if cleaned:  # 清理后确实是城市名
            city = cleaned  # 记下用户补的城市名
    if city:  # 有城市才写入字段
        fields["city"] = city  # 城市是后续问句的基础
    dates = _find_dates(text, today)  # 识别昨天/今天/明天或明确月日
    if dates:  # 有日期才写入
        fields["dates"] = dates  # 日期列表保持原话顺序
    days = _find_days(text)  # 识别“玩两天”这类天数
    if days:  # 有明确天数就写入
        fields["days"] = days  # 天数可以单独满足时间字段
        if dates and len(dates) == 1 and 1 < days <= 15:  # 只说了一个出发日又说了玩几天，补成连续日期
            try:
                start = date.fromisoformat(dates[0])  # 起始日
                fields["dates"] = [(start + timedelta(days=offset)).isoformat() for offset in range(days)]
            except ValueError:
                fields["dates"] = dates
    elif dates:  # 有日期但没有单独说天数
        fields["days"] = len(dates)  # 天数按日期跨度补上
    party = _find_party(text)  # 识别几个人
    if party is not None:  # 0 不是有效人数，None 表示没提到
        fields["party_size"] = party  # 写入人数
    elif slot == "party_size":  # 用户只回了数字时按人数接收
        only = _clean_slot_text(text).replace("个", "").replace("位", "")  # 去掉量词
        number = _cn_number(only)  # 支持阿拉伯数字和中文数字
        if number and 1 <= number <= 20:  # 限制不明显异常的人数
            fields["party_size"] = number  # 写入人数
    budget = _find_budget(text)  # 识别预算金额或“不限”
    if budget is not None:  # 0 表示明确不限预算，None 表示没提到
        fields["budget_fen"] = budget  # 写入分
    elif slot == "budget_fen":  # 用户只回了金额时按预算接收
        only = _clean_slot_text(text).replace("元", "").replace("块", "").replace(",", "")  # 去掉单位和千分位
        number = _cn_number(only)  # 支持阿拉伯数字和中文数字
        if number is not None and number >= 0:  # 允许 0 表示不限预算
            fields["budget_fen"] = int(number * 100)  # 元转分
    activities = _find_activities(text, dates, slot, city=city)  # 识别已知地点和自由描述的活动，已知城市不算活动
    if activities:  # 有活动才写入
        fields["activities"] = activities  # 活动保留名称、地点、天数和时刻
    return fields  # 只返回确实识别到的字段


def parse_spoken_draft(runtime, spoken: str) -> dict:
    """作用：从建行程原话抽出城市、日期、人数、预算和活动。
    输入：runtime、spoken。
    输出：草案字典。缺关键字段时抛出 422。
    """
    fields = parse_fields(runtime, spoken)  # 复用统一抽字段逻辑
    dates = fields.get("dates") or []  # 没提到日期时用空列表
    draft = {
        "city": fields.get("city") or "",  # 城市为空时交给校验报 422
        "dates": dates,  # 原话里的旅行日期
        "party_size": int(fields.get("party_size") or 1),  # 完整建行程时默认 1 人
        "budget_fen": int(fields.get("budget_fen") or 0),  # 没提预算时默认 0 元
        "days": int(fields.get("days") or max(1, len(dates) or 1)),  # 天数优先用原话，其次按日期跨度
        "activities": fields.get("activities") or [],  # 没提活动时交给校验报 422
        "title": f"{fields.get('city') or '未命名'} · 新行程",  # 确认后用作正式旅行标题
    }
    return validate_draft(draft)  # 和手动草案共用同一套校验


_CONFIRM_WORDS = re.compile(
    r"^(确认|确认创建|确认创建行程|确认创建旅行|确认行程|确认吧|就这样|就这样安排|就这个|创建吧|创建行程|保存吧|保存行程|生成行程|定下来|按这个安排|按这个来|完成旅行计划|完成计划|完成行程|完成旅行|完成安排|开始吧|没问题|好的|可以)[。！!，,~～\s]*$"
)  # 对话里打字的确认
_FINALIZE_WORDS = re.compile(
    r"^(?:完成旅行计划|完成计划|完成行程|完成旅行|完成安排|确认创建行程|确认创建旅行|创建行程|保存行程|生成行程|直接创建行程?)[。！!，,~～\s]*$"
)  # 明确要求直接完成/创建行程的指令，缺人数或预算时用默认定稿而不是继续追问
_CANCEL_WORDS = re.compile(
    r"^(?:那|那就|还是|先)?(?:"
    r"(?:算了|取消(?:掉|吧|草案|新建|创建|这趟|这次|行程|旅行)?)(?:[，,\s]*(?:算了|取消|不建了|不新建了|不用了|不要了))?"
    r"|不建了|不新建了|不创建了|不规划了|不想建了|不想规划了|先不建了|先不新建了|先不创建了|先不创建行程|先不保存行程|先不规划了"
    r"|不创建行程|不保存行程|取消草案|不要草案|不用了|不要了|先不用了|不需要了|不去了|不想去了|先不弄了"
    r")(?:吧|呀|啊|了|啦|呢|哦)?[。！!，,~～\s]*$"
)  # 对话里打字的取消


def _is_cancel_draft(text: str) -> bool:
    """作用：判断用户这句话是不是在取消当前新建行程草案。
    输入：text 为用户原话。
    输出：是取消意图为 True。
    """
    return bool(_CANCEL_WORDS.fullmatch((text or "").strip()))  # 只认整句取消，避免把“取消某个景点”误判成放弃草案


def _confirm_pending_draft(runtime, owner_id, thread_id, pending: dict) -> dict:
    """作用：用户在对话里打字确认时创建正式行程。
    输入：runtime、owner_id、thread_id、pending 为待确认草案缓存。
    输出：含 trip_id 和自然回执的结果。
    """
    draft_id = str(pending.get("draft_id") or "")  # 草案编号
    draft = _read(runtime, owner_id, draft_id)  # 读取已保存草案
    if not draft:  # 草案已过期或丢失
        clear_pending_draft(runtime, owner_id, thread_id)  # 清掉旧缓存
        return {"action": "chat", "text": "这份草案已经过期了，告诉我城市和时间，我重新整理一份。"}  # 请用户重说
    # 推荐景点必须先通过“加入所选/全部加入”写进草案，确认只负责保存当前草案，避免把“加入”和“确认”混为一谈。
    key = f"chat-confirm-{owner_id}-{draft_id}"  # 同一条线程重复确认只创建一次
    saved = confirm_draft(runtime, owner_id, draft_id, key, thread_id=thread_id)  # 调用正式确认
    clear_pending_draft(runtime, owner_id, thread_id)  # 创建后清掉草案上下文
    dates = draft.get("dates") or []  # 明确日期
    when = "、".join(f"{item}（{weekday_cn(date.fromisoformat(item))}）" for item in dates) if dates else f"{draft.get('days')} 天"  # 人读日期
    budget_fen = int(draft.get("budget_fen") or 0)  # 预算分
    budget = "预算不限" if budget_fen == 0 else f"总预算 {budget_fen // 100} 元"  # 0 表示不限
    replay = "（之前已经创建过）" if saved.get("replayed") else ""  # 重复确认提示
    text = f"行程已创建{replay}：{draft.get('city')}，{when}，{draft.get('party_size')} 人，{budget}。想加景点、改时间或者要路线推荐，直接跟我说就行。"  # 自然回执
    return {"action": "trip.confirm", "trip_id": saved.get("trip_id"), "plan": saved.get("plan"), "text": text, "needs_confirm": False}  # 前端据 trip_id 刷新


def _plus_minutes(start: str, minutes: int) -> str:
    """把 HH:MM 向后加若干分钟并裁到当天最后一分钟，供推荐活动补默认结束时刻。"""
    total = min(23 * 60 + 59, max(0, clock_minutes(start) + max(1, int(minutes))))
    return f"{total // 60:02d}:{total % 60:02d}"


def _activity_from_suggestion(item: dict, index: int, max_day: int) -> dict:
    """把推荐地点转成草案活动，保留坐标与时段，结束时长至少 1 小时。"""
    name = str(item.get("name") or "").strip()
    place = str(item.get("place") or name).strip()
    start = str(item.get("start") or "10:00").strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start):
        start = "10:00"
    try:
        day_value = max(1, min(max_day, int(item.get("day") or 1)))
    except (TypeError, ValueError):
        day_value = 1
    end = str(item.get("end") or "").strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end) or clock_minutes(end) <= clock_minutes(start):
        end = _plus_minutes(start, 90)
    activity = _activity(f"sug{index}", name, place, day_value, start)
    activity["end"] = end
    for geo_field in ("location", "lnglat", "ref", "poi_ref", "address"):
        if item.get(geo_field) not in (None, ""):
            activity[geo_field] = item[geo_field]
    return activity


def _clock_text_safe(raw, default: str | None = None) -> str | None:
    value = str(raw or "").strip()
    if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        return value
    return default


def _activity_busy_interval(act: dict) -> tuple[int, int, int] | None:
    """把活动换算成 (day, start_min, end_min) 占用区间，供推荐加入时避让。"""
    if not isinstance(act, dict) or str(act.get("status") or "") == "cancelled":
        return None
    try:
        day = max(1, int(act.get("day") or 1))
    except (TypeError, ValueError):
        day = 1
    start_text = _clock_text_safe(act.get("start") or act.get("checkin_time"))
    if not start_text:
        return None
    start = clock_minutes(start_text)
    end_text = _clock_text_safe(act.get("end") or act.get("start"))
    end = clock_minutes(end_text) if end_text else start + 60
    if end <= start:
        end = start + 60
    return day, start, min(end, 23 * 60 + 59)


def schedule_suggestion_activities(
    items: list[dict],
    existing: list[dict] | None = None,
    max_day: int = 1,
    *,
    default_min: int = 90,
    gap_min: int = 45,
) -> tuple[list[dict], list[str]]:
    """把推荐景点安排成不与现有活动重叠的活动。

    优先保留推荐里的天数和开始时刻；如果已被占用，就在当天找避开前后路程空档的
    空闲时段，当天排不下再顺延到其他天。返回 (新活动列表, 成功安排名称列表)。
    """
    from app.services.itinerary_planner import match_suggestion

    existing_list = [item for item in (existing or []) if isinstance(item, dict)]
    max_day = max(1, int(max_day or 1))
    busy_existing: dict[int, list[tuple[int, int]]] = {}
    for act in existing_list:
        interval = _activity_busy_interval(act)
        if interval is None:
            continue
        day, start, end = interval
        if day > max_day:
            max_day = day
        busy_existing.setdefault(day, []).append((start, end))
    busy_added: dict[int, list[tuple[int, int]]] = {}
    day_start = 8 * 60
    day_end = 22 * 60 + 30
    adds: list[dict] = []
    names: list[str] = []
    index = len(existing_list)
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        if any(match_suggestion([item], act) or str(act.get("name") or "") == name for act in existing_list):
            continue
        if any(act.get("name") == name for act in adds):
            continue
        start_text = _clock_text_safe(item.get("start"), "10:00") or "10:00"
        end_text = _clock_text_safe(item.get("end"))
        req_start = clock_minutes(start_text)
        duration = default_min
        if end_text and clock_minutes(end_text) > req_start:
            duration = max(30, min(240, clock_minutes(end_text) - req_start))
        try:
            req_day = max(1, min(max_day, int(item.get("day") or 1)))
        except (TypeError, ValueError):
            req_day = 1
        days_order = [req_day] + [day for day in range(1, max_day + 1) if day != req_day]
        placed: tuple[int, int, int] | None = None
        for day in days_order:
            existing_intervals = busy_existing.get(day, [])
            added_intervals = busy_added.get(day, [])
            candidates: list[int] = []
            if day == req_day:
                candidates.append(req_start)
            candidates.extend(range(day_start, day_end - duration + 1, 30))
            for start in candidates:
                if start < day_start or start + duration > day_end:
                    continue
                if not all(
                    start + duration + gap_min <= b_start or start >= b_end + gap_min
                    for b_start, b_end in existing_intervals
                ):
                    continue
                if not all(
                    start + duration + min(30, gap_min) <= a_start or start >= a_end + min(30, gap_min)
                    for a_start, a_end in added_intervals
                ):
                    continue
                placed = (day, start, start + duration)
                break
            if placed is not None:
                break
        if placed is None:
            # 当天和行程日期内都排不下时，不硬塞，交给回执提示。
            continue
        day, start_min, end_min = placed
        busy_added.setdefault(day, []).append((start_min, end_min))
        index += 1
        activity = _activity_from_suggestion(
            {
                **item,
                "day": day,
                "start": f"{start_min // 60:02d}:{start_min % 60:02d}",
                "end": f"{end_min // 60:02d}:{end_min % 60:02d}",
            },
            index,
            max_day,
        )
        adds.append(activity)
        names.append(name)
    return adds, names


def add_draft_suggestions(runtime, owner_id, thread_id, names: list[str] | None = None) -> dict:
    """作用：草案阶段点击“加入所选/全部加入”时，把勾选的推荐写入草案活动，不调用模型。
    输入：runtime、owner_id、thread_id、names 为选中的景点名（空表示全部）。
    输出：更新后的 trip.draft 和剩余推荐。
    """
    from app.services.itinerary_planner import match_suggestion

    pending = read_pending_draft(runtime, owner_id, thread_id)
    if not pending or not pending.get("draft_id"):
        return {"action": "chat", "text": "现在没有待确认的行程草案。先告诉我目的地、日期、人数和预算，我再给你排推荐。", "suggestions": []}
    draft = _read(runtime, owner_id, str(pending.get("draft_id") or ""))
    if not draft:
        clear_pending_draft(runtime, owner_id, thread_id)
        return {"action": "chat", "text": "这份草案已经过期了，告诉我城市和时间，我重新整理一份。", "suggestions": []}
    suggested = [item for item in (pending.get("suggested") or []) if isinstance(item, dict) and item.get("name")]
    if names:
        picked: list[dict] = []
        for raw in names:
            hit = match_suggestion(suggested, str(raw or ""))
            if hit is not None and hit not in picked:
                picked.append(hit)
        selected = picked
    else:
        selected = list(suggested)
    if not selected:
        return {
            "action": "trip.draft",
            "trip_draft": draft,
            "suggestions": _public_suggestions(suggested),
            "text": "没有匹配到可加入草案的推荐景点，请重新勾选后再试。",
            "needs_confirm": True,
        }
    existing = list(draft.get("activities") or [])
    max_day = max(
        1,
        len(draft.get("dates") or []),
        int(draft.get("days") or 1),
        max([int(item.get("day") or 1) for item in existing if isinstance(item, dict)] or [1]),
    )
    adds, added_names = schedule_suggestion_activities(selected, existing, max_day)
    selected_names = {_normalize_place(str(item.get("name") or "")) for item in selected}
    remaining = [
        item
        for item in suggested
        if _normalize_place(str(item.get("name") or "")) not in selected_names
        and not any(match_suggestion([item], act) for act in existing + adds)
    ]
    if not adds:
        return {
            "action": "trip.draft",
            "trip_draft": draft,
            "suggestions": _public_suggestions(remaining or suggested),
            "text": "这些推荐景点已经在草案里了，或者当前天数已经排不下，可以取消勾选已有景点后再试。",
            "needs_confirm": True,
        }
    saved = save_draft(runtime, owner_id, {**draft, "activities": existing + adds}, draft_id=str(draft.get("draft_id") or pending.get("draft_id")))
    pending["activities"] = saved.get("activities") or []
    if remaining:
        pending["suggested"] = remaining
    else:
        pending.pop("suggested", None)
    save_pending_draft(runtime, owner_id, thread_id, pending)
    joined = "、".join(added_names)
    more_note = "，剩余推荐可以继续勾选" if remaining else ""
    return {
        "action": "trip.draft",
        "trip_draft": saved,
        "suggestions": _public_suggestions(remaining),
        "text": f"已把{joined}加入草案{more_note}。确认无误后点“确认创建行程”，或直接回复“确认”保存为正式行程。",
        "needs_confirm": True,
    }


def _pick_suggestions_from_text(text: str, suggestions: list[dict]) -> list[dict] | None:
    """从“全部加入/加上A和B/A”里按推荐名称挑选景点；不是加入指令或含未匹配名称时返回 None。"""
    raw = (text or "").strip()
    if not raw or not suggestions:
        return None
    from app.services.itinerary_planner import match_suggestion

    match = re.match(r"^(?:那|就|请|帮我)?(?:全部|都)?(?:加上|加进|加入|添加|放进|放到)(?:这些|这几个|推荐|它们)?(.*)$", raw)
    if match:
        suffix = str(match.group(1) or "").strip(" 吧呗了。！!，,~～")
        if not suffix or suffix in {"这些", "全部", "所有", "推荐", "它们"}:
            return [item for item in suggestions if isinstance(item, dict) and item.get("name")]
        picked: list[dict] = []
        parts = [part.strip() for part in re.split(r"(?:以及|还有|和|及|跟|与|、|,|，)", suffix) if part.strip()]
        for part in parts:
            hit = match_suggestion(suggestions, part.strip(" 吧呗了。！!~～"))
            if hit is None:
                return None
            if hit not in picked:
                picked.append(hit)
        return picked or None
    if len(raw) <= 24 and not re.search(r"(不去|别去|不要|取消|删掉|去掉|不想|换掉|不加)", raw):
        hit = match_suggestion(suggestions, raw.strip(" 吧呗了。！!，,~～"))
        if hit is not None:
            return [hit]
    return None


def _auto_recommend_for_draft(runtime, owner_id, thread_id, merged: dict) -> list[dict]:
    """草案字段齐全后直接按城市/日期/天数排一版推荐路线，返回可勾选景点列表。"""
    city = str(merged.get("city") or "").strip()
    if not city:
        return []
    from app.services.itinerary_planner import plan_itinerary

    existing = [str(item.get("name") or "") for item in merged.get("activities") or [] if isinstance(item, dict)]
    try:
        planned = plan_itinerary(
            runtime,
            owner_id,
            city=city,
            dates=[str(item) for item in (merged.get("dates") or []) if str(item)],
            days=merged.get("days"),
            existing_names=existing,
            key=f"draft-{thread_id}-auto",
            trip_id=None,
        )
    except Exception:
        return []
    return [dict(item) for item in (planned.get("suggestions") or []) if isinstance(item, dict) and item.get("name")]


def confirm_draft_with_selection(runtime, owner_id, draft_id: str, key: str, thread_id: str | None = None, selected_names: list[str] | None = None) -> dict:
    """确认草案时把用户在勾选框里选中的推荐景点写入草案；selected_names=None 表示沿用全部推荐。"""
    draft = read_draft(runtime, owner_id, draft_id)
    if draft.get("confirmed_trip_id"):
        return confirm_draft(runtime, owner_id, draft_id, key, thread_id=thread_id)
    pending = read_pending_draft(runtime, owner_id, thread_id) if thread_id else None
    if pending and str(pending.get("draft_id") or "") == draft_id:
        existing = list(draft.get("activities") or [])
        # selected_names=None 表示旧客户端没有传勾选结果，保持只确认草案已有活动；
        # 传入列表（包括空列表）时按勾选结果把推荐景点写进草案。
        if selected_names is not None:
            from app.services.itinerary_planner import match_suggestion

            suggested = [item for item in (pending.get("suggested") or []) if isinstance(item, dict) and item.get("name")]
            picked: list[dict] = []
            for raw in selected_names:
                hit = match_suggestion(suggested, str(raw or ""))
                if hit is not None and hit not in picked:
                    picked.append(hit)
            max_day = max(1, len(draft.get("dates") or []) or int(draft.get("days") or 1))
            index = len(existing)
            for item in picked:
                name = str(item.get("name") or "").strip()
                if not name:
                    continue
                if any(match_suggestion([item], activity) or str(activity.get("name") or "") == name for activity in existing):
                    continue
                index += 1
                existing.append(_activity_from_suggestion(item, index, max_day))
            draft = save_draft(runtime, owner_id, {**draft, "activities": existing}, draft_id=draft_id)
        clear_pending_draft(runtime, owner_id, thread_id)
    return confirm_draft(runtime, owner_id, draft_id, key, thread_id=thread_id)


def advance_draft(runtime, owner_id, thread_id, spoken: str, model_fields: dict | None = None, model_reply: str | None = None, model_suggestions: list | None = None) -> dict:
    """作用：在空白对话里推进新建行程，缺字段时继续追问。
    输入：runtime 为运行期；owner_id 为登录用户；thread_id 为当前线程；spoken 为用户原话；model_fields/model_reply 为 live 模型补充理解结果。
    输出：trip.ask、trip.draft 或空字典；只写待确认草案，不建正式行程。
    """
    pending = read_pending_draft(runtime, owner_id, thread_id)  # 先看这条线程是否在等用户补字段
    text = (spoken or "").strip()  # 去掉首尾空白再判断
    draft_id = None  # 已有未确认草案时沿用编号
    confirm_only = False  # 草案还没齐时用户先说“确认”，只重问还缺的字段
    force_finalize = False  # 用户明确说“完成旅行计划/确认创建行程”时用默认人数和预算定稿
    if pending is None:  # 没有待补全的建行程状态
        if not looks_like_create(text):  # 普通聊天不进入建行程追问
            return {}  # 交回原有聊天流程
        base: dict = {}  # 第一句从空草案开始累积
        slot = None  # 没有正在追问的字段
    elif pending.get("draft_id"):  # 草案已生成，正在等确认或继续补充
        if _CONFIRM_WORDS.fullmatch(text):  # 用户在对话里打字确认
            return _confirm_pending_draft(runtime, owner_id, thread_id, pending)  # 直接创建正式行程
        if _is_cancel_draft(text):  # 用户放弃这份草案
            clear_pending_draft(runtime, owner_id, thread_id)  # 清掉待确认状态
            return {"action": "chat", "text": "好，这份草案先不保存了，当前没有创建行程。想重新规划随时告诉我。", "trip_draft": None, "suggestions": []}  # 可见回执
        base = dict(pending)  # 复制草案字段继续听用户补充或问建议
        draft_id = str(pending["draft_id"])  # 后续更新沿用同一份草案
        slot = None  # 草案阶段不再按单个缺失字段理解裸回答
    else:  # 已经有待补全的草案
        if _is_cancel_draft(text):  # 用户明确放弃
            clear_pending_draft(runtime, owner_id, thread_id)  # 清掉未确认状态
            return {"action": "chat", "text": "好，先不新建这趟行程，当前没有保存正式行程。", "trip_draft": None, "suggestions": []}  # 只给可见回执
        base = dict(pending)  # 复制旧字段，避免直接改缓存对象
        slot = str(base.pop("ask", "") or "") or None  # 取出上一轮追问的字段
        confirm_only = bool(_CONFIRM_WORDS.fullmatch(text))  # 字段还没齐时的确认只当作继续问剩余字段
        force_finalize = bool(_FINALIZE_WORDS.fullmatch(text)) and bool(str(base.get("city") or "").strip()) and bool(base.get("dates") or base.get("days"))
        if force_finalize:  # 城市和日期已经明确，直接补默认值定稿，不因人数/预算拦住创建
            confirm_only = False
    prev_suggested = base.pop("suggested", None) if isinstance(base.get("suggested"), list) else []  # 上一轮推荐过的地点
    fields = {} if confirm_only else parse_fields(runtime, text, slot=slot)  # 只解析这一句里出现的字段；“确认”不产生新字段
    picked_from_suggestions = False
    if not confirm_only and prev_suggested:
        # 勾选/回复推荐景点名称或“加上A和B”时，按推荐列表精确匹配并自动避开已有活动时段。
        picked = _pick_suggestions_from_text(text, prev_suggested)
        explicit_add = bool(re.match(r"^(?:那|就|请|帮我)?(?:全部|都)?(?:加上|加进|加入|添加|放进|放到)", text))
        if picked and (explicit_add or not fields.get("activities")):
            max_day = max(
                1,
                len(base.get("dates") or []) or int(base.get("days") or 1),
                max([int(item.get("day") or 1) for item in (base.get("activities") or []) if isinstance(item, dict) and int(item.get("day") or 1) > 0] or [1]),
            )
            scheduled, _ = schedule_suggestion_activities(picked, base.get("activities") or [], max_day)
            if scheduled:
                fields["activities"] = scheduled
                picked_from_suggestions = True
    # 用户把推荐加入草案时，沿用推荐里的天数和时段，避免全部落到第一天 10:00
    if fields.get("activities") and prev_suggested and not picked_from_suggestions:
        from app.services.itinerary_planner import match_suggestion

        max_day = max(1, len(base.get("dates") or fields.get("dates") or []) or int(base.get("days") or fields.get("days") or 1))
        for activity in fields["activities"]:
            hit = match_suggestion(prev_suggested, str(activity.get("name") or ""))
            if not hit:
                continue
            full_name = str(hit.get("name") or "").strip()
            if full_name:
                activity["name"] = full_name
            try:
                activity["day"] = max(1, min(max_day, int(hit.get("day") or 1)))
            except (TypeError, ValueError):
                pass
            start = str(hit.get("start") or "").strip()
            if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start):
                activity["start"] = start
                end = str(hit.get("end") or "").strip()
                if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end) or clock_minutes(end) <= clock_minutes(start):
                    end = _plus_minutes(start, 90)
                activity["end"] = end
            place = str(hit.get("place") or "").strip()
            if place:
                activity["place"] = place
            for geo_field in ("location", "lnglat", "ref", "poi_ref", "address"):
                if hit.get(geo_field) not in (None, ""):
                    activity[geo_field] = hit[geo_field]
    if "city" not in fields and not str(base.get("city") or "").strip() and not confirm_only:  # 用户可能只回了没有在表里的城市名
        cand = _bare_city_answer(text)  # 只有像裸城市回答时才接受
        if cand:  # 看起来像城市名
            fields["city"] = cand  # 记下用户补的城市名
    if not fields and not confirm_only:  # 用户只回了一个裸数字时按缺失字段判断是人数还是预算
        only = _clean_slot_text(text).replace("个", "").replace("位", "").replace("元", "").replace("块", "").replace(",", "")  # 去掉量词和单位
        number = _cn_number(only)  # 支持中文数字
        if number is not None:  # 识别到数字
            if not base.get("party_size") and 1 <= number <= 20:  # 人数在 1 到 20 之间
                fields["party_size"] = number  # 当成人数
            elif base.get("budget_fen") is None and number >= 0:  # 预算还没填
                fields["budget_fen"] = int(number * 100)  # 当成预算元转分
    if model_fields:  # live 模型补充解析出的字段，只补规则没识别到的
        fields = _fill_from_model(fields, base, model_fields)  # 规则优先，模型补空
    merged = _merge_draft(base, fields)  # 合成当前已知的全部字段
    if force_finalize:  # 明确完成指令下，未提供的人数和预算采用不阻塞的默认值
        if not merged.get("party_size"):
            merged["party_size"] = 1
        if merged.get("budget_fen") is None:
            merged["budget_fen"] = 0
    suggested = list(model_suggestions or []) if isinstance(model_suggestions, list) else []  # 这一轮模型给的地点推荐
    if not suggested and not fields.get("activities"):  # 用户没有加入新地点时保留上一轮建议
        suggested = [item for item in prev_suggested if isinstance(item, dict) and item.get("name")]
    if model_suggestions is not None and not fields.get("activities"):  # 新一轮推荐覆盖旧推荐
        suggested = list(model_suggestions or [])
    if fields.get("activities") and prev_suggested and model_suggestions is None:
        # 用户把部分推荐写进草案后，只保留还没写入的推荐，避免点过的景点反复出现。
        from app.services.itinerary_planner import match_suggestion

        added_names = [str(item.get("name") or "").strip() for item in (fields.get("activities") or []) if isinstance(item, dict)]
        remaining = []
        for item in prev_suggested:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            if any(
                _normalize_place(str(item.get("name") or "")) == _normalize_place(name) or match_suggestion([item], name)
                for name in added_names
                if name
            ):
                continue
            remaining.append(item)
        suggested = remaining
    missing = _missing_slots(merged)  # 按固定顺序找出还缺的字段
    if missing:  # 还缺字段就继续在对话里问
        merged["ask"] = missing[0]  # 记下这一轮优先追问的字段，用于裸回答识别
        if suggested:  # 保留推荐，等用户点加入或继续补字段
            merged["suggested"] = suggested
        else:
            merged.pop("suggested", None)
        save_pending_draft(runtime, owner_id, thread_id, merged)  # 保存未确认的半成品
        prefix = "" if pending is None else "好，我记下了。"  # 首轮直接问，续轮先确认收到
        if confirm_only:  # 字段还没齐就说确认时，直接追问还缺什么
            prefix = "好的，还差一点："  # 不让模型编造“已记下”或虚构活动
        text_out = _question_text(missing, prefix)  # 把缺的字段一次问清，不机械地逐个重问
        if model_reply and not confirm_only:  # live 模型给了自然回应就用
            text_out = model_reply  # 不再机械拼接模板句
        result = {
            "action": "trip.ask",
            "ask": f"ask:{missing[0]}",
            "missing_slot": missing[0],
            "text": text_out,
            "needs_confirm": True,
        }  # 只返回追问句，不建正式行程
        if suggested:
            result["suggestions"] = _public_suggestions(suggested)
        return result
    if force_finalize:  # 用户已经明确下达完成指令，直接创建正式行程并带上推荐地点
        draft = save_draft(runtime, owner_id, _draft_from_fields(merged), draft_id=draft_id)  # 字段齐了保存或更新待确认草案
        pending_body = _draft_from_fields(merged)  # 缓存里保留完整字段方便继续补充
        pending_body["draft_id"] = draft["draft_id"]  # 记住草案编号，支持打字确认和继续修改
        if suggested and not fields.get("activities"):  # 推荐地点保留到确认或点加入时再写入
            pending_body["suggested"] = suggested
        save_pending_draft(runtime, owner_id, thread_id, pending_body)  # 草案阶段保持上下文，不机械清空
        return _confirm_pending_draft(runtime, owner_id, thread_id, pending_body)
    auto_suggested = False
    if not suggested and not fields.get("activities") and not merged.get("activities"):
        # 字段刚补全时直接给出推荐路线和可勾选景点，用户不需要再额外追问“推荐行程”。
        suggested = _auto_recommend_for_draft(runtime, owner_id, thread_id, merged)
        auto_suggested = bool(suggested)
    draft = save_draft(runtime, owner_id, _draft_from_fields(merged), draft_id=draft_id)  # 字段齐了保存或更新待确认草案
    pending_body = _draft_from_fields(merged)  # 缓存里保留完整字段方便继续补充
    pending_body["draft_id"] = draft["draft_id"]  # 记住草案编号，支持打字确认和继续修改
    if suggested and not fields.get("activities"):  # 推荐地点保留到确认或点加入时再写入
        pending_body["suggested"] = suggested
    save_pending_draft(runtime, owner_id, thread_id, pending_body)  # 草案阶段保持上下文，不机械清空
    text_out = model_reply or draft_reply(draft)  # live 优先用自然回应，否则用固定草案回执
    if auto_suggested and "勾选" not in text_out:
        text_out = f"{text_out}\n已按你的行程直接排了一版推荐路线，勾选想去的景点后点“加入所选”，或直接确认创建。"
    result = {"action": "trip.draft", "trip_draft": draft, "text": text_out, "needs_confirm": True}  # 等用户点确认或继续聊
    if suggested and not fields.get("activities"):
        result["suggestions"] = _public_suggestions(suggested)
    return result


def _public_suggestions(items: list) -> list[dict]:
    """作用：把内部推荐结构收成前端展示用的字段。
    输入：items 为推荐列表。
    输出：含 name 和 place 的列表。
    """
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        row = {"name": name, "place": str(item.get("place") or name).strip()}
        for key in ("day", "start", "end", "reason", "address", "location", "walking_min", "walking_distance_m", "indoor", "from_origin"):
            if item.get(key) not in (None, ""):
                row[key] = item[key]
        out.append(row)
    return out


def _suggested_activities(items: list, existing: list | None = None) -> list[dict]:
    """作用：把推荐地点转成草案活动并按名称去重。
    输入：items 为推荐列表；existing 为已有活动。
    输出：新增活动列表。
    """
    seen = {str(item.get("name") or "") for item in (existing or []) if isinstance(item, dict)}
    out = []
    index = len(existing or [])
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name in seen:
            continue
        place = str(item.get("place") or name).strip()
        start = str(item.get("start") or "10:00")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start):
            start = "10:00"
        try:
            day_value = max(1, min(14, int(item.get("day") or 1)))
        except (TypeError, ValueError):
            day_value = 1
        end = str(item.get("end") or start).strip()
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end) or end < start:
            end = start
        index += 1
        activity = _activity(f"sug{index}", name, place, day_value, start)
        activity["end"] = end
        out.append(activity)
        seen.add(name)
    return out


async def advance_draft_conversation(runtime, owner_id, thread_id, spoken: str) -> dict:
    """作用：对话里新建行程的异步入口。live 模式先用模型理解复杂句子和相对日期。
    输入：runtime、owner_id、thread_id、spoken。
    输出：trip.ask、trip.draft 或空字典。
    """
    if getattr(runtime, "profile", "fixture") != "live":  # 离线夹具保持纯规则行为，测试稳定
        return advance_draft(runtime, owner_id, thread_id, spoken)  # 直接走确定性解析
    pending = read_pending_draft(runtime, owner_id, thread_id)  # 是否在等补字段
    text = (spoken or "").strip()  # 规范化原话
    if pending and (_is_cancel_draft(text) or _CONFIRM_WORDS.fullmatch(text)):  # 确认和取消不需要调用模型
        return advance_draft(runtime, owner_id, thread_id, text)  # 走本地确认或取消
    if pending and re.fullmatch(r"[\d一二两三四五六七八九十百千万.,，]+\s*(?:元|块|个人|人|位)?[。！!，,\s]*", text):  # 纯数字回答也不需要模型
        return advance_draft(runtime, owner_id, thread_id, text)  # 走本地字段识别，避免模型添乱
    if pending is None and not looks_like_create(text):  # 普通闲聊不进入行程抽取
        return {}  # 交回聊天流程
    slot = str((pending or {}).get("ask") or "") or None
    from app.services.trip_chat import PLAN_SUMMARY_RE, RECOMMEND_RE, local_recommendations, plan_summary_text

    if pending and RECOMMEND_RE.search(text) and str(pending.get("city") or "").strip():
        # 草案阶段优先按高德候选、天气和偏好做行程规划，模型只做辅助理解
        from app.services.itinerary_planner import (
            extract_day_hint,
            extract_interests,
            extract_origin,
            extract_radius_m,
            plan_itinerary,
            plan_itinerary_from_location,
        )

        existing = [str(item.get("name") or "") for item in pending.get("activities") or [] if isinstance(item, dict)]
        existing += [
            str(item.get("name") or "")
            for item in (pending.get("suggested") or [])
            if isinstance(item, dict) and str(item.get("name") or "").strip()
        ]
        city_value = str(pending.get("city") or "").strip()
        interests = extract_interests(text, city_value)
        origin = extract_origin(text, city_value)
        if origin:
            planned = plan_itinerary_from_location(
                runtime,
                owner_id,
                city=city_value,
                origin=origin,
                dates=[str(item) for item in (pending.get("dates") or []) if str(item)],
                days=pending.get("days"),
                day=extract_day_hint(text),
                existing_names=existing,
                interests=interests,
                radius_m=extract_radius_m(text),
                key=f"draft-{thread_id}-near",
                trip_id=None,
            )
        else:
            planned = plan_itinerary(
                runtime,
                owner_id,
                city=city_value,
                dates=[str(item) for item in (pending.get("dates") or []) if str(item)],
                days=pending.get("days"),
                existing_names=existing,
                interests=interests,
                key=f"draft-{thread_id}",
                trip_id=None,
            )
        if planned.get("status") == "origin_not_found":
            return advance_draft(
                runtime,
                owner_id,
                thread_id,
                text,
                model_reply=str(planned.get("text") or ""),
                model_suggestions=[],
            )
        if planned.get("suggestions"):
            return advance_draft(
                runtime,
                owner_id,
                thread_id,
                text,
                model_reply=planned.get("text"),
                model_suggestions=planned["suggestions"],
            )
        fresh = local_recommendations(city_value, existing)
        if fresh:
            names = "、".join(item["name"] for item in fresh)
            reply = f"结合你的{city_value}行程，推荐去：{names}。可以勾选想去的景点后点「加入所选」，也可以直接回复「确认」。"
            return advance_draft(runtime, owner_id, thread_id, text, model_reply=reply, model_suggestions=fresh)
    if pending and pending.get("suggested") and _pick_suggestions_from_text(text, pending.get("suggested") or []):
        # 直接回复推荐景点名称（或“全部加入”/“加上A和B”）时按勾选结果写入，不再交给模型自由发挥。
        return advance_draft(runtime, owner_id, thread_id, text)
    rule_fields = parse_fields(runtime, text, slot=slot) if (pending or looks_like_create(text)) else {}
    if not rule_fields.get("city") and (pending is None or slot == "city"):
        bare = _bare_city_answer(text)
        if bare:
            rule_fields["city"] = bare
    if rule_fields:  # 规则已经能抽到字段时不再调用模型，大幅节省 live 对话额度
        return advance_draft(runtime, owner_id, thread_id, text)
    if pending:  # 草案阶段的行程摘要不依赖模型，额度降级时也能回答
        if PLAN_SUMMARY_RE.search(text):
            return advance_draft(runtime, owner_id, thread_id, text, model_reply=plan_summary_text(pending))
    model = await _model_extract(runtime, owner_id, pending or {}, text)  # 调一次模型理解这一句
    return advance_draft(  # 用规则结果为主、模型结果补空
        runtime, owner_id, thread_id, text,
        model_fields=(model or {}).get("fields"),  # 模型抽出的字段
        model_reply=(model or {}).get("reply"),  # 模型的自然回应
        model_suggestions=(model or {}).get("suggestions") if model else None,  # 模型的路线推荐
    )  # 返回追问或草案


def _question_text(missing: list[str], prefix: str = "") -> str:
    """作用：把多个缺失字段合成一句自然追问。
    输入：missing 为缺失字段列表；prefix 为续轮前缀。
    输出：追问句。
    """
    return prefix + "".join(SLOT_QUESTIONS[item] for item in missing if item in SLOT_QUESTIONS)  # 一次问清所有还缺的字段


def _fill_from_model(fields: dict, base: dict, model_fields: dict) -> dict:
    """作用：用模型补充的字段填补规则解析的空缺，不覆盖用户已经明确说过的值。
    输入：fields 为本句规则解析结果；base 为已有草案；model_fields 为模型解析字段。
    输出：合并后的本句字段字典。
    """
    merged = dict(fields)  # 不直接改原字典
    for key in ("city", "dates", "days", "party_size", "budget_fen"):  # 逐个标量字段补空或更新
        if key in merged and merged[key] not in (None, "", []):  # 规则已经识别
            continue  # 规则优先
        if key in model_fields and model_fields[key] not in (None, "", []):  # 模型理解出用户这句新说的值
            merged[key] = model_fields[key]  # 补上或更新
    if "budget_fen" in model_fields and model_fields["budget_fen"] == 0 and "budget_fen" not in merged:  # 预算不限是合法值
        merged["budget_fen"] = 0  # 补上不限预算
    if model_fields.get("activities"):  # 模型识别到的真实活动
        merged["activities"] = model_fields["activities"]  # 与旧活动在 _merge_draft 里去重追加
    return merged  # 返回补全后的字段


def _parse_json_object(blob: str) -> dict | None:
    """作用：从模型输出里取出第一个 JSON 对象。
    输入：blob 为模型文本。
    输出：字典或空。
    """
    text = (blob or "").strip()  # 去掉首尾空白
    if text.startswith("```"):  # 兼容 Markdown 代码块
        text = re.sub(r"^```(?:json)?", "", text).rstrip("`").strip()  # 去掉围栏
    start, end = text.find("{"), text.rfind("}")  # 找最外层对象
    if start < 0 or end <= start:  # 没有对象
        return None  # 解析失败
    try:  # 严格解析 JSON
        data = json.loads(text[start : end + 1])  # 解析
    except json.JSONDecodeError:  # 不是合法 JSON
        return None  # 解析失败
    return data if isinstance(data, dict) else None  # 只接受字典


def _sanitize_model_fields(raw: dict, today: date) -> dict:
    """作用：校验模型抽取的字段，过滤编造或越界的值。
    输入：raw 为模型 fields；today 为当前业务日期。
    输出：可安全合并的字段。
    """
    # 城市若是“从X出发”里的出发地，不应作为目的地；规则解析已优先目的地，模型只补缺失字段
    out: dict = {}  # 结果
    city = raw.get("city")  # 城市
    if isinstance(city, str):  # 必须是字符串
        value = city.strip()  # 去空白
        if value.endswith("市") and len(value) > 2:  # 常州市按常州收
            value = value[:-1]  # 去掉市字
        if 2 <= len(value) <= 8 and re.fullmatch(r"[\u4e00-\u9fff]+", value) and value not in _CITY_BLOCK and not re.search(r"(周末|星期|礼拜|今天|明天|昨天|预算|几个|[和及跟与的游玩逛吃住])", value):  # 基本合法性
            out["city"] = value  # 记录
    dates = raw.get("dates")  # 日期列表
    if isinstance(dates, list):  # 必须是列表
        cleaned = []  # 合法日期
        for item in dates[:30]:  # 最多 30 天
            if not isinstance(item, str):  # 只接受字符串
                continue  # 跳过
            match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", item.strip())  # 只接受 ISO 格式
            if not match:  # 格式不对
                continue  # 跳过
            try:  # 校验真实日期
                parsed = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))  # 构造日期
            except ValueError:  # 不合法
                continue  # 跳过
            if today - timedelta(days=365) <= parsed <= today + timedelta(days=730) and parsed not in cleaned:  # 限制在合理时间范围并去重
                cleaned.append(parsed)  # 收集
        if cleaned:  # 有合法日期
            out["dates"] = [item.isoformat() for item in cleaned]  # 转字符串
    for key, low, high in (("days", 1, 30), ("party_size", 1, 50)):  # 整数范围字段
        value = raw.get(key)  # 读取
        if isinstance(value, (int, float)) and not isinstance(value, bool) and float(value).is_integer() and low <= int(value) <= high:  # 必须是范围内整数
            out[key] = int(value)  # 记录
    budget = raw.get("budget_fen")  # 预算分
    if budget is None and isinstance(raw.get("budget_yuan"), (int, float)) and not isinstance(raw.get("budget_yuan"), bool):  # 模型偶尔给元
        budget = int(float(raw["budget_yuan"]) * 100)  # 元转分
    if isinstance(budget, (int, float)) and not isinstance(budget, bool) and 0 <= int(budget) <= 100_000_000:  # 合法预算范围
        out["budget_fen"] = int(budget)  # 记录
    acts = raw.get("activities")  # 活动列表
    clean_acts = []  # 合法活动
    seen_acts: set[str] = set()  # 同名活动只保留一次
    city_name = str(out.get("city") or "")  # 当前识别出的城市
    if isinstance(acts, list):  # 必须是列表
        for index, item in enumerate(acts[:20]):  # 最多 20 个活动
            if not isinstance(item, dict):  # 必须是对象
                continue  # 跳过
            name = str(item.get("name") or "").strip()  # 活动名
            if _is_metadata_clause(name, city_name) or not _valid_activity_name(name, city_name):  # 过滤聊天残句、日期、城市和元信息
                continue  # 跳过
            key = _normalize_place(name)  # 按名称去重
            if key in seen_acts:  # 同名活动已收过
                continue  # 跳过
            place = str(item.get("place") or name).strip()  # 地点
            if not _valid_activity_name(place, city_name):  # 地点字段也不能是聊天残句
                place = name  # 退回活动名
            try:  # 天数容错
                day_value = max(1, min(30, int(item.get("day") or 1)))  # 限制在合理范围
            except (TypeError, ValueError):  # 非法数字
                day_value = 1  # 默认第一天
            start = str(item.get("start") or "10:00").strip()  # 时刻
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start):  # 只接受 HH:MM
                start = "10:00"  # 默认上午十点
            seen_acts.add(key)  # 记下已收名称
            clean_acts.append(_activity(f"mact{index+1}", name, place, day_value, start))  # 生成活动
    if clean_acts:  # 有合法活动
        out["activities"] = clean_acts  # 记录
    return out  # 返回校验后的字段


def _sanitize_model_suggestions(raw, city: str = "") -> list[dict]:
    """作用：校验模型推荐的景点或路线地点，过滤城市和元信息。
    输入：raw 为模型 suggestions；city 为已识别城市。
    输出：[{"name":..., "place":...}] 列表。
    """
    out: list[dict] = []
    seen: set[str] = set()
    items = raw if isinstance(raw, list) else []
    for item in items[:6]:
        if isinstance(item, str):
            name = item.strip()
            place = name
        elif isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            place = str(item.get("place") or name).strip()
        else:
            continue
        name = re.sub(r"^[\d.、)）①-⑩\s\-*•·]+", "", name).strip(" ，,。！？（）()《》「」\"“”")
        if not _valid_activity_name(name, city):
            continue
        if _is_metadata_clause(name, city):
            continue
        if any(word in name for word in ("推荐", "建议", "路线", "行程", "预算", "适合", "可以", "方案", "安排", "天", "上午", "下午", "晚上")):
            continue
        if _normalize_place(name) in seen:
            continue
        seen.add(_normalize_place(name))
        out.append({"name": name, "place": place or name})
    return out


TRIP_EXTRACT_PROMPT = """你是 TripMate 的行程规划助手。请理解用户在建行程对话里的这句话，结合当前时间和已经知道的草案，只抽取用户明确表达的信息，并用自然简短的语气回应。
规则：
1. 相对日期一定按给定的当前时间换算成 ISO 日期（YYYY-MM-DD）。例如“这周末”是最近的周六和周日，“下周末”是下一周的周六和周日，“1.31”这种写法是按 月.日 理解，没写年份且已经过去就按明年。
2. 用户没有提到的字段填 null，不要猜。dates 只在用户明确给出日期时填写；只说“玩三天”就给 days=3。
3. 活动只抽取用户真正想去的地方或活动，不要把日期、城市、人数、预算、周末这类词当成活动。
4. budget_fen 以分为单位（2000 元=200000），用户说预算不限时为 0。
5. reply 用一句简短自然的中文，温柔搭子口吻，不堆砌语气词和表情符号，不超过 160 字。不要重复询问已经知道的字段；还缺信息时自然地问还缺的字段；活动不是必填，不要主动追问有没有活动或要不要安排活动；不要声称已经保存或创建。不要替用户预订、下单或支付。
6. 如果用户是在问“推荐一些景点/路线/美食/换一些推荐”而没有给出具体要改的字段，reply 里结合已知城市和日期直接给出 2-4 个具体建议并说明适合谁，不要重复念行程，也不要反问；fields 全部留 null，并把推荐的具体景点或路线站点名放进 suggestions。不要编造票价、车次、营业时间等精确数字。
7. 如果用户补充或更改了字段（比如加一个想去的地方、改日期、改人数、改预算），只在 fields 里写这次新增或更改的值，未涉及字段保持 null。加上某个景点时放进 activities，不要放进 suggestions。
8. 只输出一个 JSON 对象，不要 Markdown：
{"fields":{"city":null,"dates":null,"days":null,"party_size":null,"budget_fen":null,"activities":null},"suggestions":[],"reply":""}
activities 的格式是 [{"name":"外滩","place":"外滩","day":1,"start":"18:00"}]；suggestions 的格式是 [{"name":"青果巷","place":"青果巷"}]。"""


async def _model_extract(runtime, owner_id, pending: dict, spoken: str) -> dict | None:
    """作用：live 模式下让模型理解用户这一句并抽取行程字段。
    输入：runtime、owner_id、pending 为已有草案字段、spoken 为用户原话。
    输出：{"fields":..., "reply":...} 或 None。
    """
    from app.agents.companion.service import now_of  # 复用业务时钟
    from app.ai.gateway import execute  # 延迟导入避免循环依赖

    now = now_of(runtime)  # 当前业务时刻
    brief = {key: pending.get(key) for key in ("city", "dates", "days", "party_size", "budget_fen") if pending.get(key) not in (None, "", [])}  # 已填字段
    if pending.get("draft_id"):  # 草案已生成
        brief["stage"] = "awaiting_confirm"  # 告诉模型正在等确认或继续补充
    if pending.get("activities"):  # 已识别的活动名
        brief["activities"] = [str(item.get("name") or "") for item in pending["activities"] if isinstance(item, dict)]  # 只给名字
    packet = {"time_context": time_context(now), "today": now.date().isoformat(), "weekday": weekday_cn(now.date()), "draft": brief, "user": spoken}  # 发给模型的上下文
    system = TRIP_EXTRACT_PROMPT + "\n当前时间：" + time_context(now)  # 把现在时间写进系统提示
    try:  # 模型不可用时退回规则解析
        model = await execute(
            runtime,
            owner_id,
            {
                "task": "chat",
                "operation": "plan",
                "operation_id": f"trip-draft-{uuid.uuid4().hex}",
                "text": json.dumps(packet, ensure_ascii=False),
                "system": system,
                "max_tokens": 600,
                "allowed_ids": [],
                "root_run_id": uuid.uuid4(),
            },
        )
    except Exception:  # 网络或额度异常都不阻塞本地追问
        return None  # 退回规则解析
    if model.get("status") != "ok" or not model.get("output"):  # 模型没成功
        return None  # 退回规则解析
    parsed = _parse_json_object(str(model["output"].get("text") or ""))  # 解析模型 JSON
    if not parsed:  # 不是合法 JSON
        return None  # 退回规则解析
    raw_fields = parsed.get("fields") if isinstance(parsed.get("fields"), dict) else {}  # 取字段
    fields = _sanitize_model_fields(raw_fields, now.date())  # 校验模型字段
    reply = parsed.get("reply")  # 模型回应
    reply = reply.strip() if isinstance(reply, str) else ""  # 必须是字符串
    reply = re.sub(r"\s+", " ", reply).strip()  # 合并换行和多余空白，适合气泡展示
    if len(reply) > 300 or re.search(r"(预订|下单|支付|已经保存|已保存|已创建|创建成功|改价|帮你订|已确认)", reply):  # 过滤越权或声称已保存的回应
        reply = ""  # 改用本地句子
    city = str(fields.get("city") or pending.get("city") or "").strip()
    suggestions = _sanitize_model_suggestions(parsed.get("suggestions"), city) if not fields.get("activities") else []
    if not suggestions and not fields.get("activities") and reply and re.search(r"(推荐|路线|景点|好玩|去哪|玩什么|攻略|美食)", spoken or ""):
        from app.services.trip_chat import infer_suggestions  # 延迟导入避免循环依赖

        suggestions = infer_suggestions(reply, city)
    return {"fields": fields, "reply": reply, "suggestions": suggestions}  # 返回解析结果


SLOT_QUESTIONS = {  # 每个缺失字段对应的简短追问
    "city": "想先去哪座城市？",
    "when": "打算哪天出发、玩几天？可以说“这周末”“12月28日到31日”或“玩三天”。",
    "party_size": "几个人一起去？",
    "budget_fen": "总预算大概多少？没有特别预算可以说“不限”。",
}


_CITY_NAMES = (  # 常见城市名，用于从聊天里识别目的地
    "上海", "杭州", "苏州", "北京", "南京", "成都", "重庆", "广州", "深圳", "西安",
    "厦门", "青岛", "武汉", "长沙", "昆明", "大理", "丽江", "三亚", "桂林", "天津",
    "沈阳", "大连", "哈尔滨", "郑州", "济南", "福州", "贵阳", "南宁", "海口", "拉萨",
    "兰州", "西宁", "银川", "太原", "合肥", "南昌", "长春", "乌鲁木齐", "呼和浩特",
    "宁波", "无锡", "常州", "徐州", "南通", "镇江", "泰州", "盐城", "淮安", "连云港",
    "佛山", "珠海", "泉州", "洛阳", "扬州", "绍兴", "嘉兴", "湖州", "温州", "金华", "台州",
)

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
_CN_DIGIT_CLASS = "零一二两三四五六七八九十百千万"  # 用于正则的中文数字字符集
_WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")  # 星期标题统一用上海时区
_WEEKDAY_INDEX = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6, "七": 6}  # 支持周天这种说法
_CITY_BLOCK = {  # 目的地说法里常见但不是城市的词
    "吃饭", "睡觉", "散步", "逛街", "看夜景", "拍照", "旅游", "旅行", "出差", "度假", "酒店", "机场",
    "车站", "朋友", "家里", "公司", "学校", "超市", "医院", "休息", "看看", "逛逛", "上课", "上班",
    "迪士尼", "迪士尼乐园", "环球影城", "欢乐谷", "外滩", "苏州河", "旧书店", "西湖", "故宫", "长城",
    "周末", "这周末", "下周末", "明天", "今天", "后天", "昨天", "晚上", "下午", "上午",
}  # 避免把活动或时间当城市


def weekday_cn(day: date) -> str:
    """作用：把日期换成中文星期。
    输入：day 为日期。
    输出：周一 到 周日。
    """
    return _WEEKDAY_NAMES[day.weekday()]  # Monday 是 0


def upcoming_weekend(today: date, weeks_ahead: int = 0) -> list[date]:
    """作用：按当前日期算出这周末或下周末的日期。
    输入：today 为当前业务日期；weeks_ahead 为往后推几周。
    输出：周六和周日两天；当天是周日时只返回当天。
    """
    monday = today - timedelta(days=today.weekday())  # 本周一
    saturday = monday + timedelta(days=5 + 7 * weeks_ahead)  # 目标周的周六
    sunday = saturday + timedelta(days=1)  # 目标周的周日
    if weeks_ahead == 0 and today.weekday() == 6:  # 今天就是周日，这周末只剩今天
        return [today]  # 只返回周日
    if weeks_ahead == 0 and today.weekday() == 5:  # 今天就是周六
        return [today, sunday]  # 周六和周日
    return [saturday, sunday]  # 其余情况返回完整周末


def time_context(now) -> str:
    """作用：把当前时刻整理成模型和用户都能读的时间提示。
    输入：now 为带时区的当前时刻。
    输出：含年月日、星期、时刻和本周末日期的一句话。
    """
    today = now.date()  # 只用日期部分判断星期
    weekend = upcoming_weekend(today)  # 本周末
    weekend_text = "、".join(f"{item.isoformat()}（{weekday_cn(item)}）" for item in weekend)  # 本周末是哪两天
    return f"现在是 {today.isoformat()} {weekday_cn(today)} {now.strftime('%H:%M')}（Asia/Shanghai），本周末是 {weekend_text}。"  # 供模型换算相对日期


def _city_candidate(raw: str) -> str:
    """作用：把目的地说法里捕获的片段收成合法城市名。
    输入：raw 为正则捕获的城市片段。
    输出：城市名或空串。
    """
    cand = (raw or "").strip()  # 去掉首尾空白
    if cand.endswith("市") and len(cand) > 2:  # “常州市”按“常州”收
        cand = cand[:-1]  # 去掉市字
    if (2 <= len(cand) <= 8 and cand not in _CITY_BLOCK and not re.search(r"(周末|星期|礼拜|今天|明天|后天|昨天|预算|几个|去哪|哪里|哪儿|[吃喝看逛买睡住走坐拍旅游])", cand)
            and not re.search(r"[和及跟与的]", cand)
            and not re.search(r"(园|馆|山|湖|街|巷|路|寺|塔|城|谷|岛|镇|村|河|江|峰|桥|宫|陵|乐园|景区|公园|广场|博物|酒店|大厦)$", cand)):  # 过滤活动、连接词、时间词和景点后缀
        return cand  # 返回识别到的城市
    return ""  # 不合法返回空串


def _find_city(text: str) -> str:
    """作用：从原话里找目的地城市，不把“从某地出发”的出发地当成目的地。
    输入：text 为用户原话。
    输出：城市名或空串。
    """
    city_text = (text or "").replace("苏州河", "")  # 景点名里的“苏州”不是目的地城市
    # 用户纠正“不是扬州，是常州”时以纠正后的目的地为准
    correction = re.search(
        r"(?:不是|不去|别去|不要去|不想去)[^，,。；;\s]{1,8}[，,\s]*(?:而是|是|应该是|改成|改为|换成)\s*([\u4e00-\u9fff]{2,4}?)"
        r"(?=玩|逛|旅游|旅行|过周末|周末|待|呆|出差|度假|吃|住|看看|出发|[一二两三四五六七八九十\d]+\s*[天个人位，。！？；;、\s]|[，,。！？；;、\s]|$)",
        city_text,
    )
    if correction:
        cand = _city_candidate(correction.group(1))
        if cand:
            return cand
    # 先去掉“从扬州出发/从扬州去”里的出发地，避免只取最早出现的城市而把出发地当目的地
    stripped = re.sub(r"(?:从|由|自)\s*[\u4e00-\u9fff]{2,6}?\s*(?:出发|启程|起程|发车|走|坐|乘)?", " ", city_text)
    # 去掉“不是扬州/不去扬州”这类否定说法，保留随后真正的目的地
    stripped = re.sub(r"(?:不是|不去|别去|不要去|不想去|取消)\s*(?:去|到)?\s*[\u4e00-\u9fff]{2,6}", " ", stripped)
    # 明确的目的地说法最可靠：从扬州出发去常州 / 想去常州玩 / 到常州
    dest_pattern = (
        r"(?:目的地(?:是|为)?|想去|要去|打算去|准备去|计划去|前往|飞往|去|到|至)\s*([\u4e00-\u9fff]{2,4}?)"
        r"(?=玩|逛|旅游|旅行|过周末|周末|待|呆|出差|度假|吃|住|看看|出发|[一二两三四五六七八九十\d]+\s*[天个人位，。！？；;、\s]|[，,。！？；;、\s]|$)"
    )
    for match in re.finditer(dest_pattern, stripped):
        cand = _city_candidate(match.group(1))
        if cand:
            return cand  # 目的地说法优先
    # 没有明确动词时，看剩余文本里有没有常见城市名（出发地已经剥掉）
    hits = [(stripped.index(name), name) for name in _CITY_NAMES if name in stripped]  # 记录每个城市第一次出现的位置
    if hits:  # 出现过常见城市名
        return min(hits)[1]  # 取最靠前的那个，避免路名里顺带出现别的城市
    return ""  # 没识别到就返回空串


def _parse_md(month: int, day: int, year: int | None, today: date) -> date | None:
    """作用：把月日补成完整日期，天没写年份且已经过去时顺延到明年。
    输入：month、day 为月日；year 可空；today 为当前业务日期。
    输出：合法日期；不合法时为 None。
    """
    base_year = year or today.year  # 没写年份先按今年
    try:  # 过滤不存在的日期
        parsed = date(base_year, month, day)  # 构造日期
    except ValueError:  # 2月30日这类输入跳过
        return None  # 不合法
    if year is None and parsed < today:  # 没写年份且已经过去，按下一年的行程理解
        try:  # 明年同日可能是闰年问题
            parsed = date(base_year + 1, month, day)  # 顺延一年
        except ValueError:  # 理论不会发生但保持稳健
            return None  # 不合法
    return parsed  # 返回完整日期


def _find_dates(text: str, today) -> list[str]:
    """作用：把昨天/今天/明天/这周末/下周X/12.28 等日期说法换成 ISO 日期。
    输入：text 为用户原话；today 为当前业务日期。
    输出：按原话顺序的日期字符串列表，没识别到为空列表。
    """
    if "昨天" in text and "今天" in text:  # 常见两天表达：昨天和今天
        return [(today - timedelta(days=1)).isoformat(), today.isoformat()]  # 按时间先后返回
    if "今天" in text and "明天" in text:  # 常见两天表达：今天和明天
        return [today.isoformat(), (today + timedelta(days=1)).isoformat()]  # 按时间先后返回
    if "明天" in text and "后天" in text:  # 另一种两天表达
        return [(today + timedelta(days=1)).isoformat(), (today + timedelta(days=2)).isoformat()]  # 按时间先后返回
    if re.search(r"(下下周|下下个周末)", text):  # 下下周末
        return [item.isoformat() for item in upcoming_weekend(today, 2)]  # 往后推两周
    if re.search(r"(下周末|下个周末)", text):  # 下周末
        return [item.isoformat() for item in upcoming_weekend(today, 1)]  # 下一周周末
    if re.search(r"(这周末|这个周末|本周末|周末)", text):  # 这周末或只说周末
        return [item.isoformat() for item in upcoming_weekend(today, 0)]  # 最近一个周末
    holiday = re.search(r"(元旦|劳动节|五一|国庆|国庆节)", text)  # 常见节日按固定公历月日换算
    if holiday:  # 找到节日词
        month_day = {"元旦": (1, 1), "劳动节": (5, 1), "五一": (5, 1), "国庆": (10, 1), "国庆节": (10, 1)}[holiday.group(1)]
        parsed = _parse_md(month_day[0], month_day[1], None, today)  # 今年的节日已过则顺延到明年
        if parsed:
            if parsed < today:  # _parse_md 对没写年份的月日可能仍返回今年
                parsed = date(parsed.year + 1, parsed.month, parsed.day)
            return [parsed.isoformat()]  # 返回单日，具体天数由“玩几天”再展开
    match = re.search(r"(下|这|本)?(?:周|星期|礼拜)([一二三四五六日天七])", text)  # 周几
    if match:  # 找到星期几的说法
        prefix = match.group(1) or ""  # 下周 / 这周 / 直接说周三
        index = _WEEKDAY_INDEX[match.group(2)]  # 目标星期几
        monday = today - timedelta(days=today.weekday())  # 本周一
        target = monday + timedelta(days=index)  # 本周目标日
        if prefix == "下":  # 明确下一周
            target += timedelta(days=7)  # 加一周
        elif target < today:  # 没写下周且本周已经过了这一天，按最近要来的一天
            target += timedelta(days=7)  # 顺延一周
        return [target.isoformat()]  # 返回单日
    if "月底" in text:  # 月底
        nxt = date(today.year + (today.month == 12), 1 if today.month == 12 else today.month + 1, 1)  # 下月初
        return [(nxt - timedelta(days=1)).isoformat()]  # 下月初前一天就是月底
    match = re.search(r"(\d+|[一二两三四五六七八九十]+)\s*天(?:后|之后)", text)  # 两天后
    if match:  # 找到相对天数
        delta = _cn_number(match.group(1))  # 中文或阿拉伯数字转整数
        if delta and 0 <= delta <= 60:  # 只接受合理范围
            return [(today + timedelta(days=delta)).isoformat()]  # 返回单日
    # 显式日期区间：12.28到1.31、12月28日到31日、10月3日-4日
    span = re.search(
        r"(?<!\d)(?:(\d{4})[年./\-])?(\d{1,2})[月./\-](\d{1,2})[日号]?\s*(?:到|至|~|～|—|-)\s*"
        r"(?:(\d{4})[年./\-])?(?:(\d{1,2})[月./\-])?(\d{1,2})[日号]?",
        text,
    )
    if span:  # 找到日期区间
        start_year = int(span.group(1)) if span.group(1) else None  # 起始年可省略
        start_month, start_day = int(span.group(2)), int(span.group(3))  # 起始月日
        end_year = int(span.group(4)) if span.group(4) else None  # 结束年可省略
        end_month = int(span.group(5)) if span.group(5) else start_month  # 结束月，省略时沿用起始月
        end_day = int(span.group(6))  # 结束日
        start_date = _parse_md(start_month, start_day, start_year, today)  # 起始日
        end_date = None  # 结束日稍后补
        base_year = end_year or (start_date.year if start_date else today.year)  # 结束年优先用显式年份
        try:
            end_date = date(base_year, end_month, end_day)  # 结束日
        except ValueError:  # 日期不合法
            end_date = None
        if start_date and end_date and end_month < start_month and end_year is None:  # 例如 12.28到1.31，结束日在明年
            try:  # 过滤非法日期
                end_date = date(start_date.year + 1, end_month, end_day)  # 跨年结束日
            except ValueError:  # 非法日期
                end_date = None  # 放弃
        if start_date and end_date and end_date < start_date and end_year is None:  # 结束日早于起始日时再顺延一年
            try:  # 过滤非法日期
                end_date = date(start_date.year + 1, end_month, end_day)  # 跨年结束日
            except ValueError:  # 非法日期
                end_date = None  # 放弃
        if start_date and end_date and 0 <= (end_date - start_date).days <= 30:  # 最多展开一个月，避免异常长区间
            return [(start_date + timedelta(days=offset)).isoformat() for offset in range((end_date - start_date).days + 1)]  # 展开区间每一天
    found: list[date] = []  # 保存明确月日解析出的日期
    for match in re.finditer(r"(?<!\d)(?:(\d{4})[年./\-])?(\d{1,2})[月./\-](\d{1,2})[日号]?(?!\s*[元块万千百折%])", text):  # 支持 10月3日、10-03、12.28、2026-10-03
        year = int(match.group(1)) if match.group(1) else None  # 写了年份就用
        parsed = _parse_md(int(match.group(2)), int(match.group(3)), year, today)  # 补全年份并校验
        if parsed:  # 合法日期才保留
            found.append(parsed)  # 收集
    if found:  # 有明确日期
        unique = []  # 去重并保持原顺序
        for item in found:  # 按原话顺序逐个处理
            if item not in unique:  # 只保留第一次出现
                unique.append(item)  # 追加到结果
        return [item.isoformat() for item in unique]  # 转成接口用的 ISO 字符串
    if "大后天" in text:  # 大后天比后天再晚一天
        return [(today + timedelta(days=3)).isoformat()]  # 返回单日
    for word, delta in (("今天", 0), ("明天", 1), ("后天", 2), ("昨天", -1)):  # 只提到一个相对日时也接受
        if word in text:  # 找到最靠前的相对词
            return [(today + timedelta(days=delta)).isoformat()]  # 返回单日日期
    return []  # 没识别到日期


def _find_days(text: str) -> int | None:
    """作用：识别“玩两天”“三天”里的天数。
    输入：text 为用户原话。
    输出：正整数天数；没提到时为 None。
    """
    for token in re.findall(r"([一二两三四五六七八九十\d]+)\s*天(?!后|之后)", text):  # 先抓数字片段，排除“两天后”这种日期
        value = _cn_number(token)  # 支持中文和阿拉伯数字
        if value and 1 <= value <= 30:  # 只接受合理旅行天数
            return value  # 返回第一个合理天数
    return None  # 没提到天数


def _find_party(text: str) -> int | None:
    """作用：识别同行人数。
    输入：text 为用户原话。
    输出：正整数人数；没提到时为 None。
    """
    match = re.search(r"(\d+|[一二两三四五六七八九十]+)\s*(?:个|位)?\s*人", text)  # 支持“2个人”“两个人”“两人”
    if match:  # 找到人数表达
        value = _cn_number(match.group(1))  # 中文转整数
        if value and 1 <= value <= 20:  # 只接受合理人数
            return value  # 返回人数
    if re.search(r"(独自|就我一个|自己一个人|单人出行)", text):  # 识别一个人出行的说法
        return 1  # 记为 1 人
    return None  # 没提到人数


def _find_budget(text: str) -> int | None:
    """作用：识别总预算，返回分。
    输入：text 为用户原话。
    输出：预算分值；明确不限时为 0；没提到时为 None。
    """
    if re.search(r"(没预算|无预算|预算不限|不限预算|不设预算|预算无所谓|预算都行|钱不是问题)", text) or re.fullmatch(r"(不限|不限制|都可以|都行)[。！!]?", text.strip()):  # 用户明确说不限预算
        return 0  # 0 表示已知且没有上限
    match = re.search(r"(?:总预算|预算|总共|一共|花费|花|大概|约)[^\d一二两三四五六七八九十百千万]{0,8}(\d+(?:\.\d+)?)\s*(万|千|百)?", text)  # 预算后面的阿拉伯数字
    if match:  # 找到金额
        unit = {"万": 10000, "千": 1000, "百": 100}.get(match.group(2) or "", 1)  # 口语单位
        return int(float(match.group(1)) * unit * 100)  # 元转分
    match = re.search(r"(\d+(?:\.\d+)?)\s*(万|千|百)?\s*(?:元|块)", text)  # 带单位的阿拉伯金额
    if match:  # 找到金额
        unit = {"万": 10000, "千": 1000, "百": 100}.get(match.group(2) or "", 1)  # 口语单位
        return int(float(match.group(1)) * unit * 100)  # 元转分
    if "一千二" in text:  # 口语“一千二”表示一千二百元
        return 120000  # 1200 元转分
    if "一千" in text:  # 口语“一千”表示一千元
        return 100000  # 1000 元转分
    match = re.search(r"[一二两三四五六七八九十百千万]+\s*(?:元|块)", text)  # 中文金额
    if match:  # 找到中文金额
        value = _cn_number(re.sub(r"[元块\s]", "", match.group(0)))  # 去掉单位再转整数
        if value is not None:  # 能解析出来才用
            return value * 100  # 元转分
    return None  # 没提到预算


def _find_activities(text: str, dates: list[str], slot: str | None = None, city: str = "") -> list[dict]:
    """作用：从原话里抽取已知地点和自由描述的活动。
    输入：text 为用户原话；dates 为已识别日期；slot 为正在追问的字段，可为空；city 为已识别城市。
    输出：活动字典列表，顺序由后续 validate_draft 按天和时刻稳定排序。
    """
    found: list[dict] = []  # 收集识别到的活动
    pieces = [piece.strip() for piece in re.split(r"[。！？；;\n，,]", text or "") if piece.strip()]  # 按停顿切成小句，方便给活动配时刻
    known = (  # 目前演示数据里已有固定名称和地点映射的三个活动
        ("苏州河", "river", "苏州河", "苏州河", "10:00", []),
        ("旧书店", "book", "旧书店", "旧书店", "13:30", []),
        ("外滩", "bund", "外滩滨江夜景漫步", "外滩", "18:00", ["江边夜景", "江边看夜景", "看夜景"]),
    )
    for token, act_id, name, place, default_start, aliases in known:  # 逐个检查已知活动
        if token not in text:  # 原话没提到就跳过
            continue  # 继续下一个已知活动
        clause = next((part for piece in pieces if token in piece for part in re.split(r"[、]", piece) if token in part), next((piece for piece in pieces if token in piece), text))  # 找包含这个活动的小句来读时刻
        start = _clock_for(clause, default_start)  # 小句里写了时刻就用，否则用默认时刻
        day = _day_for(text, token, dates)  # 沿用原有“明天是第二天、今天是第一天”的归属
        found.append(_activity(act_id, name, place, day, start, aliases=aliases))  # 加入活动列表
    known_tokens = [item[0] for item in known]  # 自由解析时要避开已处理的词
    index = 0  # 给自由活动生成不冲突的编号
    for clause in pieces:  # 逐个小句找自由描述的活动
        if any(token in clause for token in known_tokens):  # 已由已知活动处理的句子不重复解析
            continue  # 跳过
        if _is_metadata_clause(clause, city):  # 整句只在说日期、城市、人数、预算时不产生活动
            continue  # 跳过
        has_action = bool(re.search(r"(去|到|逛|看|游|玩|参观|拍照|吃|喝|住|爬|坐|打卡|体验|徒步|骑行|赏|听|买|尝|加|添|想|要)", clause))  # 动作词看整句，拆开后每个地点都继承
        for raw_part in re.split(r"(?:以及|和|及|跟|与|、|—|–|->|→|➡)", clause):  # 把“瘦西湖—东关街”这类路线按连接符拆成单个地点
            raw_part = raw_part.strip().strip("把")  # 去掉首尾空白和“把”字
            if not raw_part or _is_metadata_clause(raw_part, city):  # 空片段或纯元信息
                continue  # 跳过
            cleaned = _clean_activity_text(raw_part, city)  # 去掉城市、日期、人数、预算和口头词
            if not cleaned or _is_metadata_clause(cleaned, city):  # 去掉后没有内容或只剩日期词
                continue  # 跳过
            if slot != "activities" and not has_action:  # 没有具体动作词的小句不当活动
                continue  # 避免把“上海”或“预算1200元”当成活动
            name = cleaned.strip(" ，,。！？；;、")  # 清理残余标点
            if not _valid_activity_name(name, city):  # 太短、只剩日期词或像聊天残句都不当活动
                continue  # 跳过
            if any(_normalize_place(str(item["name"])) == _normalize_place(name) for item in found):  # 同一个活动不重复添加
                continue  # 跳过
            start = _clock_for(raw_part, "10:00")  # 自由活动默认上午十点，小句有钟点则覆盖
            day = _day_for_clause(raw_part, dates)  # 按小句里的今天/明天判断第几天
            index += 1  # 活动编号递增
            found.append(_activity(f"act{index}", name, name, day, start))  # 加入自由活动
    return found  # 返回识别到的全部活动


def _normalize_place(value: str) -> str:
    """作用：比较地点前去掉行政后缀和空白。
    输入：value 为城市或地名。
    输出：去掉“市”后的短名。
    """
    text = (value or "").strip()  # 去空白
    return text[:-1] if text.endswith("市") and len(text) > 2 else text  # 常州和常州市视为同一个地方


_CHATTER_ACTIVITY = re.compile(
    r"(我|你|您|他|她|它|咱|吗|呢|吧|啊|呀|哦|嗯|啦|嘛|哪|什么|怎么|为什么|是不是|能不能|可以吗|"
    r"几号|几月|几点|几天|几个|还记得|记住|意思|出发|帮我|查一下|查查|推荐|说说|确认|算了|取消|"
    r"不用|不要|没有|不是|就是|之前|刚才|现在|今天|明天|后天|昨天|周末|星期|礼拜|车票|火车|高铁|"
    r"酒店|预算|个人|这个|那个|一下|如果|因为|所以|但是|然后|还有|想一想|去哪儿|哪里)"
)


def _valid_activity_name(name: str, city: str = "") -> bool:
    """作用：判断候选活动名是否像真实地点，过滤聊天残句和口头语。
    输入：name 为候选活动名；city 为已识别城市。
    输出：可用为 True。
    """
    text = str(name or "").strip()  # 去空白
    if not (2 <= len(text) <= 20):  # 太短或太长的句子都不像地点名
        return False
    if not re.search(r"[\u4e00-\u9fffA-Za-z]", text):  # 至少要有文字
        return False
    if re.search(r"[\s，,。！？?？；;：:\"'“”‘’()（）\[\]【】<>《》—–\-→➡/\\|·]", text):  # 含标点、路线箭头或空格的是整句，不是单个地点
        return False
    if re.fullmatch(r"[\d./\-年月日号周周末上下午今明后这那]+", text):  # 只有日期或序号
        return False
    if _CHATTER_ACTIVITY.search(text):  # 聊天残句、问句和口头词
        return False
    if text.startswith(("从", "由", "在", "把", "给", "帮", "那", "这", "我", "你", "他", "她")):  # 从句或口头开头
        return False
    if city and text in {city, _normalize_place(city)}:  # 城市本身不是活动
        return False
    return True


def _is_metadata_clause(clause: str, city: str = "") -> bool:
    """作用：判断一个小句是否只在说日期、城市、人数、预算等行程元信息。
    输入：clause 为小句；city 为已识别城市。
    输出：是元信息为 True。
    """
    residue = clause  # 从原句副本开始剥
    residue = re.sub(r"(?:\d{4})?[年./\-]?\d{1,2}[月./\-]\d{1,2}[日号]?", " ", residue)  # 去掉明确日期
    residue = re.sub(r"(?:\d{1,2})[月./\-](?:\d{1,2})", " ", residue)  # 去掉简写月日
    for word in (  # 去掉常见时间和行程词
        "大后天", "后天", "明天", "今天", "昨天", "今晚", "明早", "明晚", "上午", "下午", "中午", "晚上", "傍晚", "早上", "清晨", "夜里", "夜间", "凌晨",
        "下下周末", "下周末", "下个周末", "这周末", "这个周末", "本周末", "周末", "下周一", "下周二", "下周三", "下周四", "下周五", "下周六", "下周日",
        "这周一", "这周二", "这周三", "这周四", "这周五", "这周六", "这周日", "周一", "周二", "周三", "周四", "周五", "周六", "周日", "周天",
        "月底", "月初", "下个月", "这个月", "明年", "今年", "年底", "假期", "元旦", "劳动节", "五一", "国庆节", "国庆", "左右", "前后", "一共", "总共", "大概",
    ):
        residue = residue.replace(word, " ")  # 去掉时间词
    residue = re.sub(r"\d{1,2}[:：]\d{2}|\d{1,2}\s*点(?:\s*\d{1,2}\s*分?|半)?", " ", residue)  # 去掉时刻
    residue = re.sub(r"(?:总预算|预算|花费|一共|总共)[^，,。；;\s]{0,12}", " ", residue)  # 去掉预算
    residue = re.sub(r"\d+(?:\.\d+)?\s*(?:万|千|百)?\s*(?:元|块)?", " ", residue)  # 去掉数字金额
    residue = re.sub(r"[一二两三四五六七八九十]+\s*(?:元|块)", " ", residue)  # 去掉中文金额
    residue = re.sub(r"(?:\d+|[一二两三四五六七八九十]+)\s*(?:个|位)?\s*人", " ", residue)  # 去掉人数
    residue = re.sub(r"(?:\d+|[一二两三四五六七八九十]+)\s*(?:个|位)", " ", residue)  # 去掉个数
    residue = re.sub(r"(?:[一二两三四五六七八九十\d]+)\s*天", " ", residue)  # 去掉天数
    residue = re.sub(r"(?:没预算|无预算|预算不限|不限预算|不设预算|预算无所谓|预算都行|不限|钱不是问题)", " ", residue)  # 去掉预算口头词
    for name in list(_CITY_NAMES) + ([city] if city else []):  # 去掉城市名
        if name:  # 空串跳过
            residue = residue.replace(name, " ")  # 替换成空白
    residue = re.sub(r"(新建行程|创建行程|建[一个条趟]?行程|安排一趟|安排行程|先给我看看安排|给我看看安排|我想|想要|打算|计划|帮我|给我|这次|这趟|然后|顺便|先|再|一下|安排|想去|要去|准备去|去|到|逛逛|逛|看看|看|玩|旅游|旅行|度过|待|呆|出发|返回|回来|的|吧|呀|啊|了|呢|和|以及|跟|与|及)", " ", residue)  # 去掉口头词和动作词
    residue = re.sub(r"[\s，,。！？；;、:：\-~～/]+", "", residue)  # 去掉空白和标点
    return not residue  # 没有剩余内容就是纯元信息


def _clean_activity_text(clause: str, city: str = "") -> str:
    """作用：把一个小句里的非活动信息剥掉，留下地点或活动名。
    输入：clause 为按停顿切出的小句；city 为已识别城市。
    输出：清理后的候选活动名，可能为空串。
    """
    cleaned = clause  # 从原句副本开始替换
    cleaned = re.sub(r"(?:\d{4})?[年.\-/]?\d{1,2}[月.\-/]\d{1,2}[日号]?", " ", cleaned)  # 去掉明确日期和 12.28 写法
    cleaned = re.sub(r"(?:昨天|今天|明天|后天|大后天|今晚|明早|明晚|上午|下午|中午|晚上|傍晚|早上|清晨|夜里|夜间|凌晨)", " ", cleaned)  # 去掉日期和时段词
    cleaned = re.sub(r"(?:下下周末|下周末|下个周末|这周末|这个周末|本周末|周末|下?周[一二三四五六日天]|(?:这|本)?(?:星期|礼拜)[一二三四五六日天]|月底|月初|下个月|这个月|明年|今年|年底|假期|元旦|劳动节|五一|国庆节|国庆|左右|前后)", " ", cleaned)  # 去掉相对日期词
    cleaned = re.sub(r"(?:\d{1,2}[:：]\d{2}|\d{1,2}\s*点(?:\s*\d{1,2}\s*分?|半)?|[零一二两三四五六七八九十]{1,3}\s*点(?:\s*[零一二两三四五六七八九十]{1,3}\s*分?|半)?)", " ", cleaned)  # 去掉时刻
    cleaned = re.sub(r"(?:总预算|预算|总共|一共|花费)[^，,。；;\s]{0,10}", " ", cleaned)  # 去掉预算说法
    cleaned = re.sub(r"(?:\d+|[一二两三四五六七八九十]+)\s*个?人", " ", cleaned)  # 去掉人数
    cleaned = re.sub(r"(?:\d+|[一二两三四五六七八九十]+)\s*个|(?:\d+|[一二两三四五六七八九十]+)\s*位", " ", cleaned)  # 去掉“1个”这种量词
    cleaned = re.sub(r"(?:[一二两三四五六七八九十\d]+)\s*天", " ", cleaned)  # 去掉天数
    cleaned = re.sub(r"(?:没预算|无预算|预算不限|不限预算|不设预算|预算无所谓|预算都行|不限|钱不是问题)", " ", cleaned)  # 去掉预算口头词
    for name in list(_CITY_NAMES) + ([city] if city else []):  # 去掉城市名，避免把目的地当活动
        if name:  # 空串跳过
            cleaned = cleaned.replace(name, " ")  # 用空格分开残余内容
    cleaned = re.sub(r"(新建(?:一)?(?:趟|个|次|份)?(?:新的?)?(?:行程|旅行|旅游|路线|计划|草案)?|创建(?:一)?(?:趟|个|次|份)?(?:新的?)?(?:行程|旅行|路线|计划|草案)?|建[一个条趟]?行程|安排一趟|安排行程|开始规划|先给我看看安排|给我看看安排|加入行程|加入草案|加入|放进|放到|加进行程|加上|加进|增加|添加|加个|换上|换成|换成去|删掉|删除|去掉|移除|拿掉|别去|不要|取消|行程里|行程|草案|一趟|加上|加|把|我想|想要|打算|计划|帮我|给我|这次|这趟|然后|顺便|先|再|一下|安排|想去|要去|准备去|参观|打卡|体验|去|到|逛逛|逛|看看|看|玩|旅游|旅行|待|呆|出发|返回|回来|的|吧|呀|啊|了|呢|和|以及|跟|与|及)", " ", cleaned)  # 去掉口头词和动作词
    return re.sub(r"\s+", "", cleaned)  # 去掉所有空白，返回紧凑候选名


def _clock_for(clause: str, default: str) -> str:
    """作用：从小句里读出一个时刻，没有就返回默认值。
    输入：clause 为小句；default 为默认 HH:MM。
    输出：HH:MM 格式时刻。
    """
    hour = None  # 先记录小时
    minute = 0  # 分钟默认整点
    match = re.search(r"(\d{1,2})[:：](\d{2})", clause)  # 18:00 写法
    if match:  # 找到冒号时刻
        hour = int(match.group(1))  # 小时
        minute = int(match.group(2))  # 分钟
    else:  # 再试“18点”“六点半”写法
        match = re.search(r"(\d{1,2})\s*点(?:\s*(\d{1,2})\s*分?|半)?", clause)  # 阿拉伯数字小时
        if match:  # 找到数字小时
            hour = int(match.group(1))  # 小时
            minute = 30 if "半" in match.group(0) else int(match.group(2) or 0)  # “半”记 30 分
        else:  # 再试中文数字小时
            match = re.search(r"([零一二两三四五六七八九十]{1,3})\s*点(?:\s*([零一二两三四五六七八九十]{1,3})\s*分?|半)?", clause)  # 中文小时
            if match:  # 找到中文小时
                hour = _cn_number(match.group(1))  # 中文数字转整数
                minute = 30 if "半" in match.group(0) else int(_cn_number(match.group(2)) or 0)  # “半”记 30 分
    if hour is None:  # 没写具体钟点
        if re.search(r"(下午|午后)", clause):  # 只说下午
            return "14:00" if default == "10:00" else default  # 自由活动下午默认两点，已知活动保留原默认
        if re.search(r"(晚上|傍晚|夜里|夜间)", clause):  # 只说晚上或傍晚
            return "19:00" if default == "10:00" else default  # 自由活动晚上默认七点
        if "中午" in clause:  # 只说中午
            return "12:00" if default == "10:00" else default  # 自由活动中午默认十二点
        return default  # 什么都没说就用默认时刻
    if hour is not None and 0 <= hour < 24 and 0 <= minute < 60:  # 合法时刻才继续
        if re.search(r"(下午|晚上|傍晚|夜里|夜间)", clause) and hour < 12:  # 下午/晚上加十二小时
            hour += 12  # 13 到 23
        elif "中午" in clause and hour < 11:  # 中午十二点前按下午算
            hour += 12  # 补成十二点后
        elif hour >= 6 and hour < 12 and not re.search(r"(上午|早上|清晨|凌晨)", clause):  # 默认把六点到十一点当傍晚
            hour += 12  # 和原有“六点”处理保持一致
        return f"{hour:02d}:{minute:02d}"  # 返回标准格式
    return default  # 不合法就用默认时刻


def _day_for_clause(clause: str, dates: list[str]) -> int:
    """作用：按小句里的相对日期判断活动属于第几天。
    输入：clause 为小句；dates 为已识别日期列表。
    输出：从 1 开始的旅行日序号。
    """
    if "明天" in clause or "第二天" in clause:  # 小句说第二天
        return 2 if len(dates) == 2 else 1  # 有两天就放第二天，否则第一天
    if "昨天" in clause or "今天" in clause:  # 小句说昨天或今天
        return 1  # 都归到第一天
    return 1  # 没写相对日时默认第一天


def _merge_draft(base: dict, fields: dict) -> dict:
    """作用：把这一句新识别的字段合并进待补全草案。
    输入：base 为已有字段；fields 为这一句新识别到的字段。
    输出：合并后的新字典。
    """
    merged = dict(base)  # 不直接修改原字典
    for key in ("city", "dates", "days", "party_size", "budget_fen"):  # 这些字段后说的覆盖先说的
        if key in fields and fields[key] not in (None, "", []):  # 只覆盖确实出现的新值
            merged[key] = fields[key]  # 写入新值
    incoming = fields.get("activities") or []  # 这一句新识别到的活动
    if incoming:  # 有活动才合并
        existing = list(merged.get("activities") or [])  # 复制已有活动
        city_name = str(merged.get("city") or fields.get("city") or "").strip()  # 当前城市
        seen = {_normalize_place(str(item.get("name") or "")) for item in existing}  # 按地点名去重，同一地点不重复排多次
        for item in incoming:  # 逐个加入新活动
            name = str(item.get("name") or "").strip()  # 活动名
            if not _valid_activity_name(name, city_name):  # 过滤聊天残句
                continue  # 跳过
            key = _normalize_place(name)  # 去重键
            if key in seen:  # 同名的活动已经存在
                continue  # 跳过
            existing.append(item)  # 追加活动
            seen.add(key)  # 记录已见
        merged["activities"] = existing  # 写回合并结果
    return merged  # 返回合并后的草案字段


def _missing_slots(draft: dict) -> list[str]:
    """作用：按固定顺序列出还缺哪些建行程字段。
    输入：draft 为当前已累积的字段。
    输出：缺失字段名列表。
    """
    missing = []  # 按对话里提问的顺序收集
    if not str(draft.get("city") or "").strip():  # 必须有城市
        missing.append("city")  # 问城市
    if not draft.get("dates") and not draft.get("days"):  # 日期和天数至少有一个
        missing.append("when")  # 问日期或天数
    if not draft.get("party_size"):  # 必须有同行人数
        missing.append("party_size")  # 问人数
    if draft.get("budget_fen") is None:  # 预算必须明确说过，0 也算说过
        missing.append("budget_fen")  # 问预算
    return missing  # 活动不强制，先把基本行程草案给用户确认


def _draft_from_fields(fields: dict) -> dict:
    """作用：把补齐后的字段收成 validate_draft 接受的草案入参。
    输入：fields 为累积的建行程字段。
    输出：草案字典。
    """
    city = str(fields.get("city") or "").strip()  # 城市去掉首尾空白
    dates = [str(item) for item in (fields.get("dates") or []) if item]  # 日期只留非空字符串
    return {
        "city": city,  # 目的地
        "dates": dates,  # 明确日期，可为空
        "party_size": int(fields.get("party_size") or 1),  # 人数
        "budget_fen": int(fields.get("budget_fen") or 0),  # 预算分，0 表示不限
        "days": int(fields.get("days") or max(1, len(dates) or 1)),  # 天数
        "activities": fields.get("activities") or [],  # 活动列表
        "title": f"{city or '未命名'} · 新行程",  # 正式旅行标题
    }


def _clean_slot_text(text: str) -> str:
    """作用：去掉用户只答一个字段时的标点和口头词。
    输入：text 为用户原话。
    输出：清理后的短文本。
    """
    cleaned = re.sub(r"(新建行程|建个行程|预算|大概|左右|吧|呀|啊|呢|的|是|有|大概)", "", text or "")  # 去掉口头词
    return re.sub(r"[\s，,。！？；;、:：]", "", cleaned)  # 去掉空白和标点


def _bare_city_answer(text: str) -> str:
    """作用：判断用户这句是不是只回答了一个城市名，避免把整句意图当成城市。
    输入：text 为用户原话。
    输出：城市名或空串。
    """
    cand = _clean_slot_text(text)  # 去掉标点和客套话
    if not (2 <= len(cand) <= 8) or not re.fullmatch(r"[\u4e00-\u9fff]+", cand):  # 必须是纯中文短句
        return ""
    if re.search(r"(新建|创建|行程|旅行|旅游|规划|安排|想法|打算|计划|想去|要去|出发|帮我|查一下|车票|火车|酒店|推荐|确认|取消|算了|不用|不要|没有|不是|今天|明天|后天|昨天|周末|星期|礼拜|上午|下午|晚上|早上|几点|多少|哪儿|哪里|怎么|玩|天|人|元|块)", cand):  # 元信息或整句意图
        return ""
    if cand.endswith("市") and len(cand) > 2:  # “常州市”按“常州”收
        cand = cand[:-1]  # 去掉市字
    return cand if len(cand) >= 2 else ""  # 太短就不是城市名


def _cn_number(text: str) -> int | None:
    """作用：把阿拉伯数字或不超过万位的中文数字转成整数。
    输入：text 为数字片段，如 2、两、十二、一千二。
    输出：整数；无法识别时为 None。
    """
    text = (text or "").strip()  # 去掉首尾空白
    if text.isdigit():  # 纯阿拉伯数字
        return int(text)  # 直接转整数
    if not text or any(ch not in _CN_DIGITS and ch not in _CN_UNITS for ch in text):  # 含未知字符就放弃
        return None  # 无法识别
    if len(text) >= 2 and text[-2] in ("千", "百", "万") and text[-1] in _CN_DIGITS and text[-1] != "零":  # 口语省略末位单位
        base = _cn_number(text[:-1])  # 先算前面的部分，如“一千”=1000
        if base is not None:  # 前缀可识别才补
            step = {"千": 100, "百": 10, "万": 1000}[text[-2]]  # 口语尾数对应单位：一千二=1200
            return base + _CN_DIGITS[text[-1]] * step  # 补上省略的单位
    total = 0  # 累计已带单位的部分
    current = 0  # 当前还没乘单位的数字
    for ch in text:  # 逐字解析
        if ch in _CN_DIGITS:  # 数字字符
            current = _CN_DIGITS[ch]  # 记录当前数字
            continue  # 继续下一个字
        unit = _CN_UNITS[ch]  # 单位字符
        if unit == 10000:  # 万位单独进位
            total = (total + (current or 1)) * unit  # 先合并当前段再乘万
            current = 0  # 清空当前数字
        else:  # 十百千
            total += (current or 1) * unit  # 单位前没数字时按一算
            current = 0  # 清空当前数字
    return total + current  # 加上最后剩余的数字


def _pending_key(runtime, owner_id, thread_id) -> str:
    """作用：生成一条对话线程的待补全建行程缓存键。
    输入：runtime、owner_id、thread_id。
    输出：缓存键字符串。
    """
    return f"trip-pending:{runtime.environment}:{owner_id}:{thread_id}"  # 按环境和用户隔离


def save_pending_draft(runtime, owner_id, thread_id, body: dict) -> None:
    """作用：保存正在追问中的半成品建行程字段。
    输入：runtime、owner_id、thread_id、body 为已累积字段。
    输出：无；同时写内存和 Redis。
    """
    key = _pending_key(runtime, owner_id, thread_id)  # 缓存键
    payload = json.dumps(body, ensure_ascii=False)  # 保持中文可读
    store = getattr(runtime, "pending_drafts", None)  # 内存兜底存储
    if store is None:  # 第一次用时创建
        runtime.pending_drafts = {}  # 挂在运行期对象上
        store = runtime.pending_drafts  # 拿到新字典
    store[key] = payload  # 先写内存
    if redis_ready(runtime.redis):  # Redis 可用时同步写
        runtime.redis.set(key, payload, ex=DRAFT_TTL)  # 一天后过期


def read_pending_draft(runtime, owner_id, thread_id) -> dict | None:
    """作用：读取正在追问中的半成品建行程字段。
    输入：runtime、owner_id、thread_id。
    输出：字段字典；没有时为 None。
    """
    key = _pending_key(runtime, owner_id, thread_id)  # 缓存键
    raw = None  # 待解析内容
    if redis_ready(runtime.redis):  # Redis 可用时优先读
        raw = runtime.redis.get(key)  # 读字符串或字节
    if raw is None:  # Redis 没命中
        raw = (getattr(runtime, "pending_drafts", None) or {}).get(key)  # 读内存兜底
    if not raw:  # 不存在或空
        return None  # 没有待补全草案
    if isinstance(raw, bytes):  # Redis 可能返回字节
        raw = raw.decode("utf-8")  # 转成字符串
    data = json.loads(raw)  # 解析 JSON
    return data if isinstance(data, dict) else None  # 只接受字典


def clear_pending_draft(runtime, owner_id, thread_id) -> None:
    """作用：清掉一条线程的待补全建行程状态。
    输入：runtime、owner_id、thread_id。
    输出：无。
    """
    key = _pending_key(runtime, owner_id, thread_id)  # 缓存键
    store = getattr(runtime, "pending_drafts", None)  # 内存兜底存储
    if store is not None:  # 存在才删除
        store.pop(key, None)  # 删除内存记录
    if redis_ready(runtime.redis):  # Redis 可用时也删
        runtime.redis.delete(key)  # 删除缓存键


def validate_draft(draft: dict) -> dict:
    """作用：聊天和手动创建共用同一套草案校验。
    输入：draft。
    输出：规范化草案。
    """
    city = str(draft.get("city") or "").strip()
    activities = []
    seen_names: set[str] = set()  # 同名活动只保留一次
    seen_ids: set[str] = set()  # 活动编号必须唯一，避免取消或删除时误伤
    for index, item in enumerate(draft.get("activities") or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        trusted_place = bool(item.get("location") or item.get("lnglat") or item.get("ref") or item.get("poi_ref"))
        if not _valid_activity_name(name, city) and not trusted_place:  # 过滤聊天残句或日期词；带地图坐标的地点名允许连接号/括号
            continue
        name_key = _normalize_place(name)  # 按地点名去重
        if name_key in seen_names:
            continue
        seen_names.add(name_key)
        act_id = str(item.get("id") or f"act{index+1}")  # 沿用传入编号或生成新编号
        if act_id in seen_ids:  # 编号冲突时补后缀，保证唯一
            act_id = f"{act_id}-{index+1}"
        seen_ids.add(act_id)
        place = str(item.get("place") or name).strip() or name  # 地点回退到名称
        activity = _activity(
            act_id,
            name,
            place,
            int(item.get("day") or 1),
            str(item.get("start") or "10:00"),
            aliases=list(item.get("aliases") or []),
            locked=bool(item.get("locked")),
            status=str(item.get("status") or "planned"),
        )
        # 保留上游传入的结束时刻和跨天标记，避免车次/住宿时间被重置为开始时刻
        end_value = str(item.get("end") or "").strip()
        if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end_value) and end_value >= activity["start"]:
            activity["end"] = end_value
        for geo_field in ("location", "lnglat", "ref", "poi_ref", "address"):
            if item.get(geo_field) not in (None, ""):
                activity[geo_field] = item[geo_field]
        if item.get("end_day"):
            try:
                activity["end_day"] = int(item["end_day"])
            except (TypeError, ValueError):
                pass
        activities.append(activity)
    if not city:
        raise TripError(422, "INVALID_INPUT")  # 城市必填，活动可以留到之后再补
    # 输出层按旅行日和本地时刻稳定排序，同日同时刻保留原顺序。
    activities = sorted(activities, key=lambda item: (int(item.get("day") or 1), clock_minutes(str(item.get("start") or "00:00"))))
    dates = [str(item) for item in (draft.get("dates") or []) if item]
    return {
        "city": city,
        "dates": dates,
        "party_size": int(draft.get("party_size") or 1),
        "budget_fen": int(draft.get("budget_fen") or 0),
        "days": int(draft.get("days") or max(1, len(dates) or 1)),
        "activities": activities,
        "title": str(draft.get("title") or f"{city} · 新行程")[:80],
    }


def save_draft(runtime, owner_id, draft: dict, draft_id: str | None = None) -> dict:
    """作用：把未确认草案存进当前用户范围。
    输入：runtime、owner_id、draft、可选 draft_id。
    输出：含 draft_id 的草案。
    """
    body = validate_draft(draft)
    draft_id = draft_id or uuid.uuid4().hex
    body["draft_id"] = draft_id
    body["confirmed_trip_id"] = ""
    _write(runtime, owner_id, draft_id, body)
    return body


def read_draft(runtime, owner_id, draft_id: str) -> dict:
    """作用：读取自己的草案。
    输入：runtime、owner_id、draft_id。
    输出：草案。没有则 404。
    """
    found = _read(runtime, owner_id, draft_id)
    if found is None:
        raise TripError(404, "NOT_FOUND")
    return found


def confirm_draft(runtime, owner_id, draft_id: str, key: str, thread_id: str | None = None) -> dict:
    """作用：确认一次后创建真实旅行和第一版计划。重复确认回放同一 trip_id。
    输入：runtime、owner_id、draft_id、幂等键、可选 thread_id。
    输出：trip_id 和计划。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")
    draft = read_draft(runtime, owner_id, draft_id)
    if draft.get("confirmed_trip_id"):
        trip_id = uuid.UUID(str(draft["confirmed_trip_id"]))
        _bind_draft_thread(runtime, owner_id, thread_id, trip_id)
        from app.services.context_manager import ContextManager

        ContextManager.migrate_draft_tasks(runtime, owner_id, thread_id, trip_id)
        from app.services.plans import read_plan

        plan = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
        return {"trip_id": str(trip_id), "plan": plan, "replayed": True}
    trip_id = create_trip(
        runtime.engine,
        owner_id,
        runtime.environment,
        f"draft-{draft_id}",
        {"title": draft["title"]},
        runtime.private_dir,
        runtime.session_secret,
        runtime.redis,
        draft["title"],
    )
    plan = {
        "city": draft["city"],
        "party_size": draft["party_size"],
        "budget_fen": draft["budget_fen"],
        "days": draft["days"],
        "dates": draft.get("dates") or [],
        "activities": draft["activities"],
        "costs": [],
    }
    saved = save_initial_plan(runtime, owner_id, trip_id, f"draft-plan-{draft_id}", plan)
    draft["confirmed_trip_id"] = str(trip_id)
    _write(runtime, owner_id, draft_id, draft)
    _bind_draft_thread(runtime, owner_id, thread_id, trip_id)
    from app.services.context_manager import ContextManager

    ContextManager.migrate_draft_tasks(runtime, owner_id, thread_id, trip_id)
    return {"trip_id": str(trip_id), "plan": saved, "replayed": False}


def _bind_draft_thread(runtime, owner_id, thread_id, trip_id) -> None:
    """作用：把聊天线程挂到刚创建的旅行上，刷新后能按旅行找回聊天记录。
    输入：runtime、owner_id、thread_id、trip_id。
    输出：无。
    """
    if not thread_id:
        return
    try:
        tid = uuid.UUID(str(thread_id))
    except (TypeError, ValueError):
        return
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text(
                "UPDATE app.threads SET trip_id = :trip_id WHERE environment = :environment AND id = :id AND trip_id IS NULL"
            ),
            {"environment": runtime.environment, "id": tid, "trip_id": trip_id},
        )


def draft_reply(draft: dict) -> str:
    """作用：按草案回执生成确认前可见句子。
    输入：draft。
    输出：短句。
    """
    dates = draft.get("dates") or []  # 明确日期
    if dates:  # 有日期时带上星期几
        days = "、".join(f"{item}（{weekday_cn(date.fromisoformat(item))}）" for item in dates)  # 人读更顺
    else:  # 没有日期只有天数
        days = f"{draft.get('days')} 天"  # 直接说天数
    names = "、".join(item["name"] for item in draft.get("activities") or [])  # 活动名
    budget_fen = int(draft.get("budget_fen") or 0)  # 预算分
    budget = "预算不限" if budget_fen == 0 else f"总预算 {budget_fen // 100} 元"  # 0 表示不限
    if names:  # 用户提到了活动
        return (
            f"草案是{draft.get('city')}，{days}，{draft.get('party_size')} 人，{budget}。"
            f"安排：{names}。确认后我再保存，现在还没有写入正式计划。"
        )  # 带活动回执
    return (
        f"草案是{draft.get('city')}，{days}，{draft.get('party_size')} 人，{budget}。"
        "具体活动可以之后再在对话里补充。确认后我再保存，现在还没有写入正式计划。"
    )  # 不带活动的回执


def _day_for(text: str, token: str, dates: list[str]) -> int:
    """作用：按原话里的今天/明天，把站点放到对应旅行日。
    输入：整句、站点词、已解析日期。
    输出：1 或 2。
    """
    for piece in re.split(r"[。！？，,]", text or ""):
        if token not in piece:
            continue
        if "明天" in piece:
            return 2 if len(dates) == 2 else 1
        if "今天" in piece:
            return 1
    return 2 if len(dates) == 2 else 1


def _activity(act_id, name, place, day, start, aliases=None, locked=False, status="planned") -> dict:
    return {
        "id": act_id,
        "name": name,
        "place": place,
        "aliases": aliases or [],
        "day": day,
        "start": start,
        "end": start,
        "status": status,
        "locked": locked,
        "reservation": locked,
        "cost_slot": None,
    }


def _key(runtime, owner_id, draft_id: str) -> str:
    return f"trip-draft:{runtime.environment}:{owner_id}:{draft_id}"


def _write(runtime, owner_id, draft_id: str, body: dict) -> None:
    payload = json.dumps(body, ensure_ascii=False)
    store = getattr(runtime, "drafts", None)
    if store is None:
        runtime.drafts = {}
        store = runtime.drafts
    store[_key(runtime, owner_id, draft_id)] = payload
    if redis_ready(runtime.redis):
        runtime.redis.set(_key(runtime, owner_id, draft_id), payload, ex=DRAFT_TTL)


def _read(runtime, owner_id, draft_id: str) -> dict | None:
    key = _key(runtime, owner_id, draft_id)
    raw = None
    if redis_ready(runtime.redis):
        raw = runtime.redis.get(key)
    if raw is None:
        raw = (getattr(runtime, "drafts", None) or {}).get(key)
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    data = json.loads(raw)
    return data if isinstance(data, dict) else None
