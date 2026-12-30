"""已有行程的对话式路线调整：推荐加入、增删地点提案和文字确认。"""
import copy
import re
import uuid

from app.services.pending_cards import drop_pending_proposal, merge_pending, read_pending
from app.services.trip_drafts import _activity, _normalize_place, parse_fields

CONFIRM_RE = re.compile(
    r"^(确认|确认创建|确认调整|确认修改|确认行程|确认吧|确认一下|好的|好吧|可以|同意|没问题|"
    r"就这个|就这样|按这个安排|按这个来|用这个|用这条|就用这个|就用这条|加入|加入行程|加入草案|"
    r"都加上|全加|加上这些|加上吧)[。！!，,~～\s]*$"
)
STRONG_CONFIRM_RE = re.compile(
    r"^(确认|确认创建|确认调整|确认修改|确认行程|确认一下|就按这个|按这个安排|用这条路线|加上这些)[。！!，,~～\s]*$"
)
REJECT_RE = re.compile(
    r"^(先不改|不要了|算了|不用了|取消|不调整|不用调整|先不用|先不调整|别改|先这样|先不改吧)[。！!，,~～\s]*$"
)
RECOMMEND_RE = re.compile(
    r"(推荐|路线|景点|好玩|去哪|玩什么|攻略|美食|吃什么|换一批|换一些|换个路线|换个地方|"
    r"规划|安排一下|怎么安排|怎么玩|怎么逛|怎么走|附近转转|附近逛逛|"
    r"接下来|排一下行程|排个行程|设计一下|设计个行程)"
)
NEARBY_AFTER_RE = re.compile(
    r"(?:在|从).{1,20}(?:之后|后面|附近|周边).{0,10}(?:加入|加一个|加个|推荐|安排|规划|行程|路线|景点)"
)
PLAN_SUMMARY_RE = re.compile(
    r"^(?:我的)?(?:行程|旅行|计划|安排)(?:是什么|有哪些|怎么样|呢|呀)?[？?。!！\s]*$|"
    r"(?:我的|现在的|这趟|这次)?(?:行程|旅行|计划|安排).{0,6}(?:是什么|有哪些|怎么样|复述|说说|看看|告诉我)|"
    r"(?:几月几[日号]|几号|什么时候|哪天)(?:去|出发|出行|走)|"
    r"(?:几月几[日号]|几号|哪天|什么时候).{0,8}(?:行程|旅行|计划|安排|出发)|"
    r"(?:行程|旅行|计划|安排).{0,8}(?:几月几[日号]|几号|哪天|什么时候)|"
    r"^(?:行程安排|行程规划|路线是什么|复述一下|复述|几号去)[？?。!！\s]*$"
)
ADD_RE = re.compile(r"(加上|加进|加入|添加|加个|增加|再加上|还要去|还想去|顺便去|放进|放到)")
ADD_SPOTS_RE = re.compile(
    r"(?:添加|加|增加|再加|补充|插入|添)(?:一个|个|几个|一些|些)?(?:景点|地点|地方|好玩的|去处|行程点)|"
    r"(?:还有|有没有|再给).{0,6}(?:推荐|其他|别的|更多).{0,6}(?:景点|地方|去处)|"
    r"(?:想|要)加.{0,4}(?:景点|地点|地方)"
)
REMOVE_RE = re.compile(r"(去掉|删掉|删除|移除|拿掉|别去|不去|取消|不要)")
_REPLACE_PREFIX = r"^\s*(?:我|我们)?(?:想要?|想|打算|准备|请|帮我|麻烦|那|就)?\s*(?:把|将)?\s*"
_REPLACE_WITH_RE = re.compile(
    _REPLACE_PREFIX
    + r"(?:第\s*([一二两三四五六七八九十\d]{1,3})\s*天)?\s*(?:的)?\s*"
    r"([\u4e00-\u9fffA-Za-z0-9·]{2,20}?)\s*(?:换成|换为|替换成|替换为|改成)\s*"
    r"([\u4e00-\u9fffA-Za-z0-9·]{2,20}?)\s*(?:吧|呗|了)?[。！!，,~～\s]*$"
)
_REPLACE_FIND_RE = re.compile(
    _REPLACE_PREFIX
    + r"(?:第\s*([一二两三四五六七八九十\d]{1,3})\s*天)?\s*(?:的)?\s*"
    r"([\u4e00-\u9fffA-Za-z0-9·]{2,20}?)\s*"
    r"(?:换一个地方|换个地方|换一处|换一个|换个|换掉|替换掉|换别的|换其他|换一下|换成别的|重新换一个|换一换)\s*[。！!，,~～\s]*$"
)
_DAY_CN = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

# 模型不可用或额度降级时的本地兜底推荐，只给具体地点名，不编造票价和营业时间
LOCAL_SPOTS = {
    "常州": ["环球恐龙城", "天目湖", "淹城春秋乐园", "红梅公园", "青果巷", "天宁寺", "常州博物馆", "东坡公园"],
    "扬州": ["瘦西湖", "东关街", "个园", "何园", "大运河博物馆", "宋夹城", "皮市街", "大明寺"],
    "杭州": ["西湖", "灵隐寺", "河坊街", "西溪湿地", "雷峰塔", "京杭大运河", "龙井村", "南宋御街"],
    "上海": ["外滩", "豫园", "武康路", "上海博物馆", "朱家角", "陆家嘴滨江", "田子坊", "静安寺"],
    "苏州": ["拙政园", "平江路", "苏州博物馆", "虎丘", "山塘街", "留园", "金鸡湖", "网师园"],
    "南京": ["中山陵", "夫子庙", "老门东", "南京博物院", "明孝陵", "玄武湖", "总统府", "鸡鸣寺"],
    "北京": ["故宫", "天坛", "颐和园", "南锣鼓巷", "八达岭长城", "什刹海", "国家博物馆", "景山公园"],
    "成都": ["宽窄巷子", "武侯祠", "锦里", "成都大熊猫繁育研究基地", "杜甫草堂", "春熙路", "人民公园", "文殊院"],
    "西安": ["秦始皇兵马俑博物馆", "大雁塔", "回民街", "西安城墙", "陕西历史博物馆", "钟鼓楼", "大唐不夜城", "碑林"],
    "厦门": ["鼓浪屿", "曾厝垵", "环岛路", "厦门大学", "南普陀寺", "沙坡尾", "中山路", "植物园"],
    "青岛": ["栈桥", "八大关", "五四广场", "崂山", "小鱼山", "啤酒博物馆", "信号山", "劈柴院"],
    "武汉": ["黄鹤楼", "东湖", "户部巷", "湖北省博物馆", "江汉路", "昙华林", "武汉大学", "粮道街"],
    "长沙": ["橘子洲", "岳麓山", "太平街", "湖南省博物馆", "坡子街", "文和友", "谢子龙影像艺术馆", "杜甫江阁"],
    "广州": ["广州塔", "沙面", "陈家祠", "上下九", "北京路", "白云山", "越秀公园", "永庆坊"],
    "深圳": ["世界之窗", "大梅沙", "莲花山公园", "华侨城创意园", "深圳湾公园", "南头古城", "东门老街", "仙湖植物园"],
    "重庆": ["洪崖洞", "解放碑", "磁器口", "李子坝", "长江索道", "鹅岭二厂", "南山一棵树", "湖广会馆"],
    "昆明": ["滇池", "云南大学", "翠湖公园", "昆明老街", "石林", "西山龙门", "斗南花市", "官渡古镇"],
    "大理": ["大理古城", "洱海", "双廊", "崇圣寺三塔", "喜洲古镇", "苍山", "才村码头", "洋人街"],
    "丽江": ["丽江古城", "玉龙雪山", "束河古镇", "黑龙潭", "白沙古镇", "木府", "狮子山", "蓝月谷"],
    "三亚": ["亚龙湾", "天涯海角", "蜈支洲岛", "大东海", "南山文化旅游区", "鹿回头", "椰梦长廊", "第一市场"],
    "桂林": ["象鼻山", "漓江", "阳朔西街", "遇龙河", "龙脊梯田", "两江四湖", "十里画廊", "訾洲公园"],
}


def local_recommendations(city: str, existing_names: list[str] | None = None, limit: int = 4) -> list[dict]:
    """作用：模型不可用时按城市给出本地兜底推荐。
    输入：city 为城市名；existing_names 为已在行程里的地点；limit 为返回数量。
    输出：[{"name":..., "place":...}] 列表。
    """
    key = _normalize_place(city or "")
    spots = LOCAL_SPOTS.get(key) or LOCAL_SPOTS.get(key.replace("市", ""))
    if not spots:
        return []
    taken = {_normalize_place(str(name or "")) for name in (existing_names or []) if str(name or "").strip()}
    fresh = [name for name in spots if _normalize_place(name) not in taken]
    picked = (fresh or spots)[:limit]
    return [{"name": name, "place": name} for name in picked]


def plan_summary_text(plan: dict) -> str:
    """作用：把当前行程整理成对话可读的一段摘要。
    输入：plan 为计划字典。
    输出：中文摘要。
    """
    city = str(plan.get("city") or "").strip() or "目的地待定"
    dates = [str(item) for item in (plan.get("dates") or []) if item]
    days = int(plan.get("days") or (len(dates) if dates else 1) or 1)
    if dates:
        when = "、".join(dates) + (f"（共 {days} 天）" if days > len(dates) else "")
    else:
        when = f"{days} 天（具体日期还没定）"
    people = int(plan.get("party_size") or 1)
    budget_fen = plan.get("budget_fen")
    budget = "预算不限" if budget_fen in (0, None) else f"预算 {int(budget_fen) // 100} 元"
    acts = [str(item.get("name") or "") for item in plan.get("activities") or [] if item.get("name") and item.get("status") != "cancelled"]
    schedule = "；".join(
        f"第{int(item.get('day') or 1)}天 {str(item.get('start') or '')} {str(item.get('name') or '')}".strip()
        for item in plan.get("activities") or []
        if item.get("name") and item.get("status") != "cancelled"
    ) or "还没有具体安排"
    tail = f"目前安排了：{'、'.join(acts)}。" if acts else "目前还没有具体活动，需要的话我可以推荐几个景点。"
    return f"这趟行程去{city}，{when}，{people} 人，{budget}。{tail}"

REASON_TEXT = {
    "BUDGET_EXCEEDED": "会超出预算",
    "LOCKED_REMOVED": "固定项不能删除",
    "LOCKED_MOVED": "固定项不能移动",
    "NEGATIVE_INTERVAL": "时间顺序不对",
    "LOCKED_OVERLAP": "会和固定行程冲突",
    "RETURN_CONFLICT": "会赶不上返程车辆/固定返程安排",
    "TRAVEL_UNKNOWN": "缺少路程信息",
    "PRICE_UNKNOWN": "有费用需要先核实",
    "UNAPPROVED_COST": "需要先确认额外消费",
    "TRAVEL_GAP_CONFLICT": "景点之间的路程时间不够",
    "TIME_OVERLAP": "活动时间有重叠",
    "ORDER_CONFLICT": "活动先后顺序冲突",
    "ROUTE_UNKNOWN": "暂时缺少可信的路程耗时",
    "BUFFER_UNKNOWN": "缺少出发前的缓冲时间",
    "WINDOW_CONFLICT": "超出了开放/营业时间",
    "CROSS_DAY_UNSUPPORTED": "活动会跨到第二天",
    "MISSING_DURATION": "缺少停留时长",
    "MISSING_START": "缺少开始时间",
    "MISSING_DAY": "缺少安排日期",
    "TARGET_NOT_FOUND": "没找到对应的行程活动",
}


_DEFAULT_SUGGESTION_MINUTES = 90


def _clock_minutes(value: str) -> int:
    """把 HH:MM 转成当天自 00:00 起的分钟数。"""
    hour, minute = value.split(":", 1)
    return int(hour) * 60 + int(minute)


def _format_clock(minutes: int) -> str:
    """把当天分钟数收成 HH:MM，限制在当天有效范围内。"""
    value = max(0, min(23 * 60 + 59, int(minutes)))
    return f"{value // 60:02d}:{value % 60:02d}"


def _cn_day_number(token: str) -> int | None:
    """识别“第几天”里的中文或阿拉伯数字。"""
    text = str(token or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text in _DAY_CN:
        return _DAY_CN[text]
    if "十" in text:
        left, right = text.split("十", 1)
        return (_DAY_CN.get(left, 1) if left else 1) * 10 + (_DAY_CN.get(right, 0) if right else 0)
    return None


def parse_replace_request(text: str) -> dict | None:
    """作用：识别“把 A 换成 B / 把 A 换一个地方 / 换掉 A”这类替换表达。
    输入：text 为用户原话。
    输出：{kind:'replace'|'suggest', target, replacement, day}；不是替换表达返回 None。
    """
    spoken = str(text or "").strip()
    if not spoken:
        return None
    match = _REPLACE_WITH_RE.search(spoken)
    if match:
        day = _cn_day_number(match.group(1))
        target = _clean_target(match.group(2))
        replacement = _clean_target(match.group(3))
        if target and replacement:
            return {"kind": "replace", "target": target, "replacement": replacement, "day": day}
    match = _REPLACE_FIND_RE.search(spoken)
    if match:
        day = _cn_day_number(match.group(1))
        target = _clean_target(match.group(2))
        if target:
            return {"kind": "suggest", "target": target, "replacement": "", "day": day}
    return None


def _replace_target_info(activity: dict) -> dict:
    """把被替换的行程活动收成前端可展示的稳定信息。"""
    return {
        "activity_id": str(activity.get("id") or ""),
        "name": str(activity.get("name") or ""),
        "day": int(activity.get("day") or 1),
        "start": str(activity.get("start") or ""),
        "end": str(activity.get("end") or ""),
    }


def normalize_replace_suggestions(suggestions: list[dict], replace_target: dict) -> list[dict]:
    """作用：把替换候选的时间对齐到被替换活动的原时段，方便前端展示与后续替换。
    输入：suggestions 为推荐候选；replace_target 含 day/start。
    输出：新的候选列表（不改原对象），day 和连续 90 分钟时段已对齐。
    """
    rows: list[dict] = []
    try:
        base_start = _clock_minutes(str(replace_target.get("start") or "09:30"))
    except (TypeError, ValueError):
        base_start = 9 * 60 + 30
    try:
        day = max(1, int(replace_target.get("day") or 1))
    except (TypeError, ValueError):
        day = 1
    for index, item in enumerate(suggestions or []):
        if not isinstance(item, dict) or not item.get("name"):
            continue
        row = {key: value for key, value in item.items() if key not in {"day", "start", "end"}}
        start_min = min(23 * 60 + 30, base_start + index * _DEFAULT_SUGGESTION_MINUTES)
        row["day"] = day
        row["start"] = _format_clock(start_min)
        row["end"] = _format_clock(min(23 * 60 + 59, start_min + _DEFAULT_SUGGESTION_MINUTES))
        rows.append(row)
    return rows


def _clean_target(raw: str) -> str:
    """作用：把用户说的增删目标清理成地点名。
    输入：raw 为原始片段。
    输出：地点名或空串。
    """
    text = (raw or "").strip().strip(" ，,。！？；;、:：\"“”'‘’「」《》")
    text = re.sub(r"^(?:把|将|那个|这个|一下)", "", text).strip()
    text = re.sub(r"(?:吧|呀|啊|呢|了|这个|那个|这项|那项|景点|活动|行程|安排)$", "", text).strip()
    text = text.strip(" ，,。！？；;、:：\"“”'‘’「」《》")
    if text in {"行程", "路线", "这次", "调整", "修改", "确认", "这个", "那个"}:
        return ""
    return text


def _existing_names(item: dict) -> list[str]:
    """作用：取出一个计划活动可用于匹配的名称和别名。
    输入：item 为计划活动。
    输出：名称列表。
    """
    names = [str(item.get("name") or ""), str(item.get("place") or "")]
    names.extend(str(alias) for alias in item.get("aliases") or [])
    return [name.strip() for name in names if name and name.strip()]


def _match_activity(activities: list[dict], name: str) -> dict | None:
    """作用：按名称、地点或别名在计划里找对应的活动。
    输入：activities 为当前活动列表；name 为目标名称。
    输出：匹配活动或空。
    """
    target = _normalize_place(_clean_target(name))
    if len(target) < 2:
        return None
    for item in activities:
        for candidate in _existing_names(item):
            normalized = _normalize_place(candidate)
            if len(normalized) < 2:
                continue
            if target == normalized or target in normalized or normalized in target:
                return item
    return None


def _suggestion_activities(suggestions: list[dict], existing: list[dict], plan: dict) -> tuple[list[dict], list[str]]:
    """作用：把推荐地点转成新增活动，跳过已在行程里的地点，并自动避开已有活动时段。
    输入：suggestions 为推荐列表；existing 为当前活动；plan 为当前计划。
    输出：(新增活动列表, 新增名称列表)。
    """
    from app.services.trip_drafts import schedule_suggestion_activities

    max_day = max(
        1,
        len(plan.get("dates") or []),
        int(plan.get("days") or 1),
        max([int(item.get("day") or 1) for item in (existing or []) if isinstance(item, dict) and int(item.get("day") or 1) > 0] or [1]),
    )
    adds, names = schedule_suggestion_activities(
        suggestions,
        existing,
        max_day,
        default_min=_DEFAULT_SUGGESTION_MINUTES,
    )
    for item in adds:
        item["id"] = f"chat-{uuid.uuid4().hex[:8]}"
    return adds, names


def _edit_requests(runtime, text: str) -> tuple[list[str], list[dict]]:
    """作用：从一句话里抽出要删除和要新增的地点。
    输入：runtime、text 为用户原话。
    输出：(删除名称列表, 新增活动列表)。
    """
    removes: list[str] = []
    adds: list[dict] = []
    for match in REMOVE_RE.finditer(text or ""):
        after = text[match.end():]
        chunk = re.split(r"[。！？；;\n，,]", after, maxsplit=1)[0]
        if not chunk.strip():
            continue
        for part in re.split(r"(?:以及|和|及|跟|与|、)", chunk):
            name = _clean_target(part)
            if name and name not in removes:
                removes.append(name)
    if ADD_RE.search(text or ""):
        fields = parse_fields(runtime, text)
        adds = [item for item in fields.get("activities") or [] if isinstance(item, dict) and item.get("name")]
        if not adds:
            match = ADD_RE.search(text or "")
            if match:
                chunk = re.split(r"[。！？；;\n，,]", text[match.end():], maxsplit=1)[0]
                for part in re.split(r"(?:以及|和|及|跟|与|、)", chunk):
                    name = _clean_target(part)
                    if name and len(name) <= 20 and re.search(r"[\u4e00-\u9fff]", name):
                        adds.append(_activity(f"chat-{uuid.uuid4().hex[:8]}", name, name, 1, "10:00"))
    cleaned_adds: list[dict] = []
    seen: set[str] = set()
    for item in adds:
        name = _clean_target(str(item.get("name") or ""))
        if not name or name in seen:
            continue
        seen.add(name)
        cleaned_adds.append({**item, "name": name, "place": str(item.get("place") or name)})
    return removes, cleaned_adds


def _reason_text(reasons: list[str]) -> str:
    """作用：把校验原因码换成用户能懂的一句话。
    输入：reasons 为原因码列表。
    输出：中文原因。
    """
    labels = [REASON_TEXT.get(code, code) for code in reasons or []]
    return "、".join(dict.fromkeys(labels)) or "当前计划有冲突"


def _summary_of(removed: list[dict], added_names: list[str]) -> str:
    """作用：生成变更摘要。
    输入：removed 为被移除的活动；added_names 为新增名称。
    输出：短句。
    """
    parts: list[str] = []
    if added_names:
        parts.append("新增「" + "」「".join(added_names) + "」")
    if removed:
        parts.append("移除「" + "」「".join(str(item.get("name") or "") for item in removed) + "」")
    return "，".join(parts)


def _store_proposal(runtime, owner_id, trip_id, created: dict, summary: str) -> dict:
    """作用：把新提案记入待确认卡片并返回给前端。
    输入：runtime、owner_id、trip_id、created 为提案结果、summary 为摘要。
    输出：前端用的 proposal 字段。
    """
    proposal = {
        "proposal_id": str(created["proposal_id"]),
        "preview_ref": str(created["preview_ref"]),
        "base_revision": int(created["base_revision"]),
        "summary": summary,
    }
    if created.get("diff"):
        proposal["diff"] = created["diff"]
    if created.get("reasons"):
        proposal["reasons"] = created["reasons"]
    timing = created.get("timing")
    if isinstance(timing, dict) and timing:
        proposal["check"] = {
            "verdict": timing.get("verdict"),
            "policy": timing.get("policy"),
            "conflicts": timing.get("conflicts") or [],
            "unverified_edges": timing.get("unverified_edges") or [],
            "affected": timing.get("affected") or [],
            "options": timing.get("options") or [],
            "evidence_expires_at": timing.get("evidence_expires_at") or "",
        }
    before = read_pending(runtime, owner_id, trip_id) or {}
    after = dict(before)
    after.pop("suggested", None)
    after.pop("replace_target", None)
    after.pop("itinerary_options", None)
    after.pop("ask", None)
    after.pop("spoken", None)
    after["proposal"] = proposal
    if not merge_pending(runtime, owner_id, trip_id, before, after):
        from app.services.trips import TripError

        raise TripError(409, "PENDING_CHANGED")
    return proposal


def adopt_itinerary_option(runtime, owner_id, trip_id, key: str, *, option_id: str = "", index: int | None = None, kind: str = "", adopt_option: dict | None = None) -> dict:
    """作用：采纳冲突/体检返回的备选方案，基于当前正式版本重新校验并生成新的待确认提案。
    输入：runtime、owner_id、trip_id、幂等键和方案编号/序号/类型（或直接给 adopt_option）。
    输出：新的待确认提案；不直接写正式行程。
    """
    from app.agents.planner.service import create_proposal
    from app.services.plans import read_plan
    from app.services.trips import TripError

    pending = read_pending(runtime, owner_id, trip_id) or {}
    packet = pending.get("itinerary_options") if isinstance(pending.get("itinerary_options"), dict) else {}
    if not packet and not isinstance(adopt_option, dict):
        raise TripError(409, "OPTION_EXPIRED")
    options = [item for item in (packet.get("options") or []) if isinstance(item, dict)]
    selected: dict | None = None
    if isinstance(adopt_option, dict) and adopt_option:
        selected = copy.deepcopy(adopt_option)
    elif option_id:
        selected = next((item for item in options if str(item.get("option_id") or "") == option_id), None)
    elif index is not None:
        try:
            position = int(index)
        except (TypeError, ValueError):
            position = 0
        if 1 <= position <= len(options):
            selected = copy.deepcopy(options[position - 1])
    elif kind:
        selected = next((item for item in options if str(item.get("kind") or "") == kind), None)
    elif len(options) == 1:
        selected = copy.deepcopy(options[0])
    if selected is None:
        raise TripError(404, "OPTION_NOT_FOUND")
    current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    if current is None:
        raise TripError(404, "NOT_FOUND")
    packet_revision = packet.get("base_revision")
    if packet_revision is not None and int(packet_revision) != int(current["revision"]):
        raise TripError(409, "VERSION_CONFLICT")
    source_goal = copy.deepcopy(packet.get("goal") or {}) if isinstance(packet.get("goal"), dict) else {}
    if not source_goal and isinstance(adopt_option, dict):
        source_goal = copy.deepcopy(adopt_option.get("goal") or {}) if isinstance(adopt_option.get("goal"), dict) else {}
    option_kind = str(selected.get("kind") or "").strip().lower()
    if option_kind == "reflow":
        source_goal["policy"] = "reflow"
    elif option_kind == "shorter_duration":
        target = str(selected.get("activity_id") or "").strip()
        duration = selected.get("duration_min", selected.get("duration_minutes"))
        if not target or duration is None:
            raise TripError(422, "BAD_OPTION")
        source_goal["adopt_option"] = {"kind": "shorter_duration", "activity_id": target, "duration_min": duration}
    elif option_kind == "earlier_start":
        target = str(selected.get("activity_id") or "").strip()
        start = str(selected.get("start") or "").strip()
        if not target or not start:
            raise TripError(422, "BAD_OPTION")
        source_goal["adopt_option"] = {"kind": "earlier_start", "activity_id": target, "start": start}
    else:
        raise TripError(422, "BAD_OPTION")
    created = create_proposal(
        runtime,
        owner_id,
        trip_id,
        f"{key}-option",
        {"base_revision": int(current["revision"]), "goal": source_goal},
    )
    summary = str(selected.get("summary") or packet.get("summary") or "采纳备选方案")
    if created.get("status") != "needs_confirmation":
        new_options = (created.get("timing") or {}).get("options") or []
        if new_options:
            before = read_pending(runtime, owner_id, trip_id) or {}
            after = dict(before)
            after["itinerary_options"] = {
                "option_set_id": str(uuid.uuid4()),
                "summary": summary,
                "base_revision": int(current["revision"]),
                "goal": source_goal,
                "options": new_options,
            }
            after.pop("ask", None)
            after.pop("spoken", None)
            merge_pending(runtime, owner_id, trip_id, before, after)
        reasons = "、".join(str(item) for item in (created.get("reasons") or [])[:3]) or "仍然存在约束冲突"
        return {
            "action": "chat",
            "text": f"采纳这个备选方案后仍不能通过行程检查（{reasons}），行程保持原样。",
            "options": new_options,
            "needs_confirm": False,
        }
    proposal = _store_proposal(runtime, owner_id, trip_id, created, summary)
    text = f"已按备选方案生成待确认提案：{summary}。确认前正式行程不变，回复“确认”后生效。"
    return {
        "action": "plan.propose",
        "text": text,
        "proposal": proposal,
        "needs_confirm": True,
        "timing": created.get("timing") or {},
        "changes": (created.get("diff") or {}).get("changes") or [],
    }


def _accept_proposal(runtime, owner_id, trip_id, proposal: dict, key: str) -> dict:
    """作用：接受一张待确认提案并清理卡片。
    输入：runtime、owner_id、trip_id、proposal、key。
    输出：commit_decision 的结果。
    """
    from app.services.plans import commit_decision

    pid = str(proposal.get("proposal_id") or "")
    base_rev = int(proposal.get("base_revision") or 0)
    preview_ref = str(proposal.get("preview_ref") or "")
    result = commit_decision(
        runtime,
        owner_id,
        uuid.UUID(pid),
        f"{key}-accept",
        "accept",
        base_rev,
        preview_ref,
        f'"{base_rev}"',
    )
    drop_pending_proposal(runtime, owner_id, trip_id, pid)
    _clear_pending_fields(runtime, owner_id, trip_id, ("suggested", "replace_target", "ask", "spoken"))
    return result


def _clear_pending_fields(runtime, owner_id, trip_id, fields: tuple[str, ...]) -> None:
    """作用：从待确认缓存里移除指定字段，其他卡片保留。
    输入：runtime、owner_id、trip_id、fields。
    输出：无。
    """
    before = read_pending(runtime, owner_id, trip_id) or {}
    after = dict(before)
    changed = False
    for field in fields:
        if field in after:
            after.pop(field, None)
            changed = True
    if changed:
        merge_pending(runtime, owner_id, trip_id, before, after)


def _decision_error(code: str) -> str:
    """作用：把确认失败的错误码换成自然提示。
    输入：code 为错误码。
    输出：提示句。
    """
    if code in {"PROPOSAL_EXPIRED", "PROPOSAL_CLOSED", "PREVIEW_MISMATCH", "NOT_FOUND", "EVIDENCE_EXPIRED", "EVIDENCE_REFRESHED"}:
        return "路程证据或行程约束已经变化，这张改动卡已经失效，没有提交。请重新预览要改什么，新方案会给出新的选项。"
    if code in {"PRECONDITION", "VERSION_CONFLICT"}:
        return "行程已有新版本，这张改动卡没有提交。请重新说一次要改什么。"
    return "这次确认没有提交成功，行程保持原样，请再试一次。"


_KEEP_REPLACE_TARGET = object()


def _save_suggestions(runtime, owner_id, trip_id, suggestions: list[dict], *, replace_target=_KEEP_REPLACE_TARGET) -> None:
    """作用：把推荐景点记到待确认缓存，刷新后还能看到。
    输入：runtime、owner_id、trip_id、suggestions；replace_target 为替换目标，
         不传时保留已有替换上下文，传 None 时清掉替换上下文。
    输出：无。
    """
    before = read_pending(runtime, owner_id, trip_id) or {}
    after = dict(before)
    after["suggested"] = suggestions
    if replace_target is None:
        after.pop("replace_target", None)
    elif isinstance(replace_target, dict) and replace_target.get("name"):
        after["replace_target"] = replace_target
    merge_pending(runtime, owner_id, trip_id, before, after)


def _select_suggestions(suggested: list[dict], names: list[str] | None) -> list[dict]:
    """作用：按用户明确说到的地点名从待加入推荐里筛出目标；未给名称时取全部。
    输入：suggested 为待确认推荐；names 为可选地点名列表。
    输出：筛选后的推荐列表。
    """
    if not names:
        return list(suggested)
    from app.services.itinerary_planner import match_suggestion

    picked: list[dict] = []
    seen: set[str] = set()
    for raw in names:
        hit = match_suggestion(suggested, str(raw or ""))
        if hit is None:
            continue
        key = _normalize_place(str(hit.get("name") or ""))
        if key and key not in seen:
            seen.add(key)
            picked.append(hit)
    return picked


def _suggested_conflict_failure(runtime, owner_id, trip_id, created: dict, goal: dict, summary: str, names: list[str]) -> dict:
    """作用：推荐加入未通过时间校验时的统一回执；有备选方案就保存供后续采纳。
    输入：created 为提案结果、goal 为原目标、summary 为摘要、names 为待加入名称。
    输出：chat 结果，必要时附带 options；至少说明清楚具体原因或还需要补充的信息，不直接报错码。
    """
    timing = created.get("timing") if isinstance(created.get("timing"), dict) else {}
    options = timing.get("options") or []
    input_errors = [item for item in (timing.get("input_errors") or []) if isinstance(item, dict)]
    conflicts = [item for item in (timing.get("conflicts") or []) if isinstance(item, dict)]
    reasons = created.get("reasons") or []
    _clear_pending_fields(runtime, owner_id, trip_id, ("suggested", "replace_target", "ask", "spoken"))
    joined = "、".join(names or [])
    if options:
        before = read_pending(runtime, owner_id, trip_id) or {}
        after = dict(before)
        after["itinerary_options"] = {
            "option_set_id": str(uuid.uuid4()),
            "summary": summary or "加入推荐地点",
            "base_revision": int(created.get("base_revision") or 0),
            "goal": copy.deepcopy(goal),
            "options": options,
        }
        after.pop("ask", None)
        after.pop("spoken", None)
        merge_pending(runtime, owner_id, trip_id, before, after)
        option_text = "；".join(str(item.get("summary") or "").strip().rstrip("。；; ") for item in options if item.get("summary"))
        return {
            "action": "chat",
            "text": f"我想把{joined}加入行程时发现时间安排需要调整：{_reason_text(reasons)}。可选方案：{option_text}。回复“选第1个方案”或重新告诉我时间。",
            "suggestions": [],
            "options": options,
        }
    # 先说明为什么不能直接加入：优先展示具体输入缺失或时间冲突的明细。
    if input_errors:
        detail = "；".join(str(item.get("message") or "") for item in input_errors if item.get("message")) or _reason_text(reasons)
        return {
            "action": "chat",
            "text": f"要加入{joined}，我还需要再确认一下：{detail}。你可以直接补充日期、开始时间或停留时长，或者告诉我“按智能分配”，我会自动安排。",
            "suggestions": [],
        }
    if conflicts:
        details = []
        for item in conflicts[:3]:
            message = str(item.get("message") or "").strip()
            if message:
                details.append(message)
        detail_text = "；".join(details) or _reason_text(reasons)
        return {
            "action": "chat",
            "text": f"我试着把{joined}和现有行程一起重排，但暂时没能排开：{detail_text}。你可以告诉我可以调整哪一天/哪些活动，或者允许我重新分配这些景点的日期，我再给你一版待确认方案。",
            "suggestions": [],
        }
    return {
        "action": "chat",
        "text": f"我试着把{joined}加入并重新安排行程，但当前约束下没有排开（{_reason_text(reasons)}）。可以让我把其中一部分景点换到其他日期，或减少一个景点后再试。",
        "suggestions": [],
    }


def _find_activity_in_list(activities: list[dict], *, target_id: str = "", target_name: str = "", day=None) -> dict | None:
    """按活动 ID 或名称（可带第几天）在当前活动里定位目标。"""
    if target_id:
        for item in activities:
            if str(item.get("id") or "") == str(target_id):
                return item
    name = str(target_name or "").strip()
    if not name:
        return None
    pool = activities
    if day is not None:
        try:
            day_value = int(day)
        except (TypeError, ValueError):
            day_value = 0
        if day_value > 0:
            day_pool = [item for item in activities if int(item.get("day") or 1) == day_value]
            if day_pool:
                pool = day_pool
    return _match_activity(pool, name)


def _replacement_activities(target: dict, picked: list[dict], activities: list[dict]) -> tuple[list[dict], list[str]]:
    """把选中的替换候选放到被替换活动的原时段，返回新增活动列表和名称。"""
    target_id = str(target.get("id") or "")
    others = [item for item in activities if str(item.get("id") or "") != target_id]
    try:
        day = max(1, int(target.get("day") or 1))
    except (TypeError, ValueError):
        day = 1
    start_raw = str(target.get("start") or "10:00").strip()
    if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start_raw):
        cursor = _clock_minutes(start_raw)
    else:
        cursor = 10 * 60
    adds: list[dict] = []
    names: list[str] = []
    for item in picked or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or _match_activity(others, name):
            continue
        if any(str(act.get("name") or "") == name for act in adds):
            continue
        place = str(item.get("place") or name).strip()
        duration = _DEFAULT_SUGGESTION_MINUTES
        try:
            raw_duration = item.get("duration_min", item.get("duration_minutes"))
            if raw_duration is not None and int(raw_duration) > 0:
                duration = int(raw_duration)
        except (TypeError, ValueError):
            duration = _DEFAULT_SUGGESTION_MINUTES
        if cursor >= 23 * 60 + 30:
            break
        end_min = min(23 * 60 + 59, cursor + duration)
        if end_min <= cursor:
            break
        activity = _activity(f"chat-{uuid.uuid4().hex[:8]}", name, place, day, _format_clock(cursor))
        activity["end"] = _format_clock(end_min)
        for field in ("ref", "location", "lnglat"):
            value = item.get(field)
            if value not in (None, "", [], {}):
                activity[field] = value
        adds.append(activity)
        names.append(name)
        cursor = end_min
    return adds, names


def suggest_replacements(
    runtime,
    owner_id,
    trip_id,
    key: str,
    *,
    target_name: str = "",
    target_activity_id: str = "",
    day: int | None = None,
    exclude_names: list[str] | None = None,
) -> dict:
    """作用：为“把某个行程活动换一个地方”生成替换候选，并带上 replace_target 标记。
    输入：runtime、owner_id、trip_id、幂等键、目标活动信息、可选排除名称。
    输出：replace.recommend（含 suggestions 和 replace_target）或 chat 回执。
    """
    from app.services.itinerary_planner import plan_itinerary, plan_itinerary_from_location
    from app.services.plans import read_plan

    current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    if current is None:
        return {"action": "chat", "text": "现在还没有正式行程，暂时不能替换行程里的活动。", "suggestions": []}
    plan = current.get("plan") or {}
    activities = [item for item in plan.get("activities") or [] if item.get("status") != "cancelled"]
    target = _find_activity_in_list(activities, target_id=target_activity_id, target_name=target_name, day=day)
    if target is None:
        return {
            "action": "chat",
            "text": f"行程里没找到要更换的地点「{target_name or '未指定'}」。可以告诉我第几天的哪个活动。",
            "suggestions": [],
        }
    if target.get("locked") or target.get("reservation") or str(target.get("status") or "") == "visited":
        return {"action": "chat", "text": f"「{target.get('name')}」已锁定、已预约或已到访，不能替换。", "suggestions": []}
    existing_names = [name for item in activities for name in _existing_names(item)]
    existing_names.extend(str(name) for name in (exclude_names or []) if str(name).strip())
    city = str(plan.get("city") or "").strip()
    dates = [str(item) for item in (plan.get("dates") or []) if str(item)]
    origin = str(target.get("place") or target.get("name") or "").strip()
    planned: dict = {}
    if origin:
        try:
            planned = plan_itinerary_from_location(
                runtime,
                owner_id,
                city=city,
                origin=origin,
                dates=dates,
                days=plan.get("days"),
                day=int(target.get("day") or 1),
                existing_names=existing_names,
                radius_m=1500,
                max_spots=4,
                key=f"{key}-repl-near-{uuid.uuid4().hex[:6]}",
                trip_id=trip_id,
                allow_city_fallback=True,
            )
        except Exception:
            planned = {}
    if not planned.get("suggestions"):
        try:
            planned = plan_itinerary(
                runtime,
                owner_id,
                city=city,
                dates=[],
                days=2,
                existing_names=existing_names,
                key=f"{key}-repl-city-{uuid.uuid4().hex[:6]}",
                trip_id=trip_id,
            )
        except Exception:
            planned = {}
    raw = [dict(item) for item in (planned.get("suggestions") or []) if isinstance(item, dict) and item.get("name")]
    info = _replace_target_info(target)
    fresh = normalize_replace_suggestions(raw, info)[:4]
    taken = {_normalize_place(name) for name in existing_names if str(name or "").strip()}
    rows: list[dict] = []
    seen: set[str] = set()
    for item in fresh:
        name_key = _normalize_place(str(item.get("name") or ""))
        if not name_key or name_key in seen or name_key in taken:
            continue
        seen.add(name_key)
        item["replace_for"] = str(target.get("name") or "")
        rows.append(item)
    if not rows:
        return {
            "action": "chat",
            "text": f"暂时没找到可以替换「{target.get('name')}」的合适地点，可以扩大范围或换个类别再试。",
            "suggestions": [],
        }
    _save_suggestions(runtime, owner_id, trip_id, rows, replace_target=info)
    names_text = "、".join(str(item.get("name") or "") for item in rows)
    text = (
        f"想替换第{info['day']}天的「{info['name']}」，先给你找了这些备选：{names_text}。"
        "勾选想换上的地点，点“替换所选”会先生成改动预览，确认后才会写进正式行程。"
    )
    return {
        "action": "replace.recommend",
        "suggestions": rows,
        "replace_target": info,
        "text": text,
    }


def replace_suggestions(
    runtime,
    owner_id,
    trip_id,
    key: str,
    *,
    names: list[str] | None = None,
    target_activity_id: str = "",
    target_name: str = "",
    day: int | None = None,
    confirm: bool = False,
) -> dict:
    """作用：把选中的推荐地点替换行程里的指定活动，先生成提案（或确认时立即提交）。
    输入：runtime、owner_id、trip_id、幂等键；names 为选中的替换地点；
         target_* 可显式指定目标，未指定时沿用 pending.replace_target；confirm=True 立即确认。
    输出：plan.propose / plan.accept 或 chat 回执。
    """
    from app.agents.planner.service import create_proposal
    from app.services.plans import commit_decision, read_plan
    from app.services.trips import TripError

    current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    if current is None:
        return {"action": "chat", "text": "现在没有可以替换的行程地点。", "suggestions": []}
    plan = current.get("plan") or {}
    activities = [item for item in plan.get("activities") or [] if item.get("status") != "cancelled"]
    pending = read_pending(runtime, owner_id, trip_id) or {}
    replace_target = pending.get("replace_target") if isinstance(pending.get("replace_target"), dict) else {}
    target_id = target_activity_id or str(replace_target.get("activity_id") or "")
    tname = target_name or str(replace_target.get("name") or "")
    tday = day if day is not None else replace_target.get("day")
    target = _find_activity_in_list(activities, target_id=target_id, target_name=tname, day=tday)
    if target is None:
        return {
            "action": "chat",
            "text": f"行程里没找到要替换的地点「{tname or '未指定'}」，行程保持原样。",
            "suggestions": [],
        }
    if target.get("locked") or target.get("reservation") or str(target.get("status") or "") == "visited":
        return {"action": "chat", "text": f"「{target.get('name')}」已锁定、已预约或已到访，不能替换。", "suggestions": []}
    suggested = [item for item in pending.get("suggested") or [] if isinstance(item, dict) and item.get("name")]
    if names:
        picked = _select_suggestions(suggested, names)
        if not picked:
            picked = [{"name": str(raw).strip(), "place": str(raw).strip()} for raw in names if str(raw).strip()]
    else:
        picked = list(suggested)
    if not picked:
        return {"action": "chat", "text": "现在没有可以用来替换的推荐地点，请先让我推荐几个备选。", "suggestions": []}
    adds, add_names = _replacement_activities(target, picked, activities)
    if not adds:
        return {"action": "chat", "text": "所选地点已经在行程里了，不需要替换。", "suggestions": []}
    goal = {
        "keep_locks": True,
        "policy": "reflow",
        "remove_activity_ids": [str(target.get("id") or "")],
        "add_activities": adds,
    }
    target_day = int(target.get("day") or 1)
    target_display = str(target.get("name") or "")
    joined = "」「".join(add_names)
    summary = f"把第{target_day}天的「{target_display}」替换为「{joined}」"
    try:
        created = create_proposal(
            runtime,
            owner_id,
            trip_id,
            f"{key}-{'replace' if confirm else 'replace-propose'}",
            {"base_revision": int(current["revision"]), "goal": goal},
        )
    except TripError as exc:
        return {"action": "chat", "text": _decision_error(exc.code), "suggestions": []}
    if created.get("status") != "needs_confirmation":
        return _suggested_conflict_failure(runtime, owner_id, trip_id, created, goal, summary, add_names)
    if confirm:
        try:
            result = commit_decision(
                runtime,
                owner_id,
                uuid.UUID(str(created["proposal_id"])),
                f"{key}-replace-accept",
                "accept",
                int(created["base_revision"]),
                str(created["preview_ref"]),
                f'"{int(created["base_revision"])}"',
            )
        except TripError as exc:
            return {"action": "chat", "text": _decision_error(exc.code), "suggestions": []}
        _clear_pending_fields(runtime, owner_id, trip_id, ("suggested", "replace_target", "ask", "spoken", "proposal"))
        return {
            "action": "plan.accept",
            "trip_id": str(trip_id),
            "revision": result.get("revision"),
            "text": f"已把第{target_day}天的「{target_display}」替换为「{joined}」，行程已经更新。",
            "suggestions": [],
        }
    try:
        proposal = _store_proposal(runtime, owner_id, trip_id, created, summary)
    except TripError as exc:
        return {"action": "chat", "text": _decision_error(exc.code), "suggestions": []}
    return {
        "action": "plan.propose",
        "proposal": proposal,
        "needs_confirm": True,
        "text": f"我在行程里把第{target_day}天的「{target_display}」替换为「{joined}」。确认前正式计划不变，点“确认调整”或回复“确认”后生效。",
        "suggestions": [],
    }


def refresh_suggestions(runtime, owner_id, trip_id, thread_id, key: str) -> dict:
    """作用：卡片上的“换一批”：替换语境下重新找替换备选，普通推荐下重新生成不相交的推荐。
    输入：runtime、owner_id、trip_id、thread_id、幂等键。
    输出：含 suggestions 的结果。
    """
    from app.services.itinerary_planner import extract_interests, plan_itinerary
    from app.services.plans import read_plan

    current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    if current is None:
        return {"action": "chat", "text": "现在没有可以更换的推荐地点。", "suggestions": []}
    pending = read_pending(runtime, owner_id, trip_id) or {}
    previous = [item for item in pending.get("suggested") or [] if isinstance(item, dict) and item.get("name")]
    exclude = [str(item.get("name") or "") for item in previous if str(item.get("name") or "").strip()]
    replace_target = pending.get("replace_target") if isinstance(pending.get("replace_target"), dict) else {}
    if replace_target.get("name"):
        return suggest_replacements(
            runtime,
            owner_id,
            trip_id,
            key,
            target_name=str(replace_target.get("name") or ""),
            target_activity_id=str(replace_target.get("activity_id") or ""),
            day=replace_target.get("day"),
            exclude_names=exclude,
        )
    plan = current.get("plan") or {}
    activities = [item for item in plan.get("activities") or [] if item.get("status") != "cancelled"]
    existing = [name for item in activities for name in _existing_names(item)]
    existing.extend(exclude)
    city = str(plan.get("city") or "").strip()
    planned = plan_itinerary(
        runtime,
        owner_id,
        city=city,
        dates=[str(item) for item in (plan.get("dates") or []) if str(item)],
        days=plan.get("days"),
        existing_names=existing,
        key=f"{key}-refresh-{uuid.uuid4().hex[:6]}",
        trip_id=trip_id,
    )
    raw = [dict(item) for item in (planned.get("suggestions") or []) if isinstance(item, dict) and item.get("name")]
    fresh = [item for item in raw if not _match_activity(activities, str(item.get("name") or ""))]
    if not fresh:
        return {"action": "chat", "text": "暂时没有更多新的推荐地点了，可以换个范围或关键词再试。", "suggestions": []}
    _save_suggestions(runtime, owner_id, trip_id, fresh, replace_target=None)
    names_text = "、".join(str(item.get("name") or "") for item in fresh)
    return {
        "action": "chat",
        "suggestions": fresh,
        "text": f"换了一批新的推荐：{names_text}。勾选想去的地点，点“加入所选”即可和原行程一起重新安排时间。",
    }


def confirm_suggestions(runtime, owner_id, trip_id, key: str, *, names: list[str] | None = None, arrangement: dict | None = None) -> dict:
    """作用：把待确认的推荐地点加入正式行程（先创建提案并立即确认）。
    输入：runtime、owner_id、trip_id、幂等键；names 可选，只加入用户点名的推荐。
    输出：plan.accept 或 chat 回执。
    """
    from app.agents.planner.service import create_proposal
    from app.services.plans import commit_decision, read_plan
    from app.services.trips import TripError

    current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    if current is None:
        return {"action": "chat", "text": "现在没有可以加入行程的推荐地点。", "suggestions": []}
    plan = current.get("plan") or {}
    activities = [item for item in plan.get("activities") or [] if item.get("status") != "cancelled"]
    pending = read_pending(runtime, owner_id, trip_id) or {}
    if isinstance(pending.get("replace_target"), dict) and pending.get("replace_target", {}).get("name"):
        return replace_suggestions(runtime, owner_id, trip_id, key, names=names, confirm=True)
    suggested = [item for item in pending.get("suggested") or [] if isinstance(item, dict) and item.get("name")]
    if names:
        suggested = _select_suggestions(suggested, names)
    if not suggested:
        return {"action": "chat", "text": "现在没有待加入行程的推荐地点。", "suggestions": []}
    adds, add_names = _suggestion_activities(suggested, activities, plan)
    if not adds:
        _clear_pending_fields(runtime, owner_id, trip_id, ("suggested", "replace_target", "ask", "spoken"))
        return {"action": "chat", "text": "这些地点已经在行程里了，不需要重复加入。", "suggestions": []}
    goal = {"keep_locks": True, "policy": "reflow", "add_activities": adds}
    if not isinstance(arrangement, dict) and (
        str(getattr(runtime, "profile", "fixture")) == "live" or callable(getattr(runtime, "replan_model", None))
    ):
        try:
            from app.agents.planner.replan import arrange_for_pending_suggestions_sync

            arrangement = arrange_for_pending_suggestions_sync(runtime, owner_id, trip_id, names=names, key=f"{key}-arrange")
        except Exception:
            arrangement = None
    if isinstance(arrangement, dict):
        from app.agents.planner.replan import apply_arrangement_to_goal

        goal = apply_arrangement_to_goal(goal, activities, adds, arrangement)
    summary = _summary_of([], add_names)
    try:
        created = create_proposal(
            runtime,
            owner_id,
            trip_id,
            f"{key}-suggest",
            {"base_revision": int(current["revision"]), "goal": goal},
        )
    except TripError as exc:
        return {"action": "chat", "text": _decision_error(exc.code), "suggestions": []}
    if created.get("status") != "needs_confirmation":
        return _suggested_conflict_failure(runtime, owner_id, trip_id, created, goal, summary, add_names)
    try:
        result = commit_decision(
            runtime,
            owner_id,
            uuid.UUID(str(created["proposal_id"])),
            f"{key}-suggest-accept",
            "accept",
            int(created["base_revision"]),
            str(created["preview_ref"]),
            f'"{int(created["base_revision"])}"',
        )
    except TripError as exc:
        return {"action": "chat", "text": _decision_error(exc.code), "suggestions": []}
    _clear_pending_fields(runtime, owner_id, trip_id, ("suggested", "replace_target", "ask", "spoken", "proposal"))
    joined = "、".join(add_names)
    return {
        "action": "plan.accept",
        "trip_id": str(trip_id),
        "revision": result.get("revision"),
        "text": f"已按推荐把{joined}加入行程，行程已经更新。",
        "suggestions": [],
    }


def propose_suggestions(runtime, owner_id, trip_id, key: str, *, names: list[str] | None = None, arrangement: dict | None = None) -> dict:
    """作用：为待确认的推荐地点生成改动预览提案，等待用户再确认。
    输入：runtime、owner_id、trip_id、幂等键；names 可选，只加入用户点名的推荐。
    输出：plan.propose 或 chat 回执。
    """
    from app.agents.planner.service import create_proposal
    from app.services.plans import read_plan
    from app.services.trips import TripError

    current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    if current is None:
        return {"action": "chat", "text": "现在没有可以加入行程的推荐地点。", "suggestions": []}
    plan = current.get("plan") or {}
    activities = [item for item in plan.get("activities") or [] if item.get("status") != "cancelled"]
    pending = read_pending(runtime, owner_id, trip_id) or {}
    if isinstance(pending.get("replace_target"), dict) and pending.get("replace_target", {}).get("name"):
        return replace_suggestions(runtime, owner_id, trip_id, key, names=names, confirm=False)
    suggested = [item for item in pending.get("suggested") or [] if isinstance(item, dict) and item.get("name")]
    if names:
        suggested = _select_suggestions(suggested, names)
    if not suggested:
        return {"action": "chat", "text": "现在没有待加入行程的推荐地点。", "suggestions": []}
    adds, add_names = _suggestion_activities(suggested, activities, plan)
    if not adds:
        _clear_pending_fields(runtime, owner_id, trip_id, ("suggested", "replace_target", "ask", "spoken"))
        return {"action": "chat", "text": "这些地点已经在行程里了，不需要重复加入。", "suggestions": []}
    goal = {"keep_locks": True, "policy": "reflow", "add_activities": adds}
    if not isinstance(arrangement, dict) and (
        str(getattr(runtime, "profile", "fixture")) == "live" or callable(getattr(runtime, "replan_model", None))
    ):
        try:
            from app.agents.planner.replan import arrange_for_pending_suggestions_sync

            arrangement = arrange_for_pending_suggestions_sync(runtime, owner_id, trip_id, names=names, key=f"{key}-arrange")
        except Exception:
            arrangement = None
    if isinstance(arrangement, dict):
        from app.agents.planner.replan import apply_arrangement_to_goal

        goal = apply_arrangement_to_goal(goal, activities, adds, arrangement)
    summary = _summary_of([], add_names)
    try:
        created = create_proposal(
            runtime,
            owner_id,
            trip_id,
            f"{key}-suggest-propose",
            {"base_revision": int(current["revision"]), "goal": goal},
        )
    except TripError as exc:
        return {"action": "chat", "text": _decision_error(exc.code), "suggestions": []}
    if created.get("status") != "needs_confirmation":
        return _suggested_conflict_failure(runtime, owner_id, trip_id, created, goal, summary, add_names)
    try:
        proposal = _store_proposal(runtime, owner_id, trip_id, created, summary)
    except TripError as exc:
        return {"action": "chat", "text": _decision_error(exc.code), "suggestions": []}
    return {
        "action": "plan.propose",
        "proposal": proposal,
        "needs_confirm": True,
        "text": f"我在行程里{summary}。确认前正式计划不变，点“确认调整”或回复“确认”后生效。",
    }


def reject_suggestions(runtime, owner_id, trip_id) -> dict:
    """作用：放弃当前待加入的推荐地点，不改正式行程。
    输入：runtime、owner_id、trip_id。
    输出：chat 回执。
    """
    _clear_pending_fields(runtime, owner_id, trip_id, ("suggested", "replace_target", "ask", "spoken"))
    return {"action": "chat", "text": "好，推荐地点先不加入行程，行程保持原样。", "suggestions": []}


def align_suggestions_for_existing(
    suggestions: list[dict],
    activities: list[dict],
    plan: dict,
) -> list[dict]:
    """作用：把已有行程的推荐景点时间对齐到空闲时段，并保留理由等展示字段。
    输入：suggestions 为规划器给出的推荐；activities 为现有活动；plan 为当前计划。
    输出：整理后的推荐列表（含不冲突的 day/start/end）。
    """
    from app.services.trip_drafts import schedule_suggestion_activities

    items = [dict(item) for item in (suggestions or []) if isinstance(item, dict) and str(item.get("name") or "").strip()]
    if not items:
        return []
    max_day = max(
        1,
        len(plan.get("dates") or []),
        int(plan.get("days") or 1),
        max([int(item.get("day") or 1) for item in (activities or []) if isinstance(item, dict) and int(item.get("day") or 1) > 0] or [1]),
    )
    scheduled, _ = schedule_suggestion_activities(items, activities, max_day)
    by_name = {str(item.get("name") or ""): item for item in scheduled}
    aligned: list[dict] = []
    for item in items:
        hit = by_name.get(str(item.get("name") or ""))
        if hit is None:
            continue
        merged = dict(item)
        merged["day"] = hit.get("day", item.get("day", 1))
        merged["start"] = hit.get("start")
        merged["end"] = hit.get("end")
        for field in ("place", "location", "lnglat", "ref"):
            if hit.get(field) not in (None, "", [], {}):
                merged[field] = hit.get(field)
        aligned.append(merged)
    return aligned


def handle_trip_plan_chat(runtime, owner_id, trip_id, thread_id, spoken: str, key: str, model_text: str | None = None, arrangement: dict | None = None) -> dict:
    """作用：已有行程里处理路线推荐、增删地点和文字确认。
    输入：runtime、owner_id、trip_id、thread_id、spoken、key、model_text 为本轮模型回复。
    输出：需要覆盖或附加到回执的字段；未命中时为空字典。
    """
    from app.agents.planner.service import create_proposal
    from app.services.plans import commit_decision, read_plan
    from app.services.trips import TripError

    current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    if current is None:
        return {}
    plan = current.get("plan") or {}
    activities = [item for item in plan.get("activities") or [] if item.get("status") != "cancelled"]
    pending = read_pending(runtime, owner_id, trip_id) or {}
    proposal = pending.get("proposal") if isinstance(pending.get("proposal"), dict) else None
    suggested = [item for item in pending.get("suggested") or [] if isinstance(item, dict) and item.get("name")]
    text = (spoken or "").strip()

    if CONFIRM_RE.fullmatch(text):
        if proposal:
            try:
                result = _accept_proposal(runtime, owner_id, trip_id, proposal, key)
            except TripError as exc:
                drop_pending_proposal(runtime, owner_id, trip_id, str(proposal.get("proposal_id") or ""))
                _clear_pending_fields(runtime, owner_id, trip_id, ("ask", "spoken"))
                return {"action": "plan.dismiss", "text": _decision_error(exc.code)}
            summary = str(proposal.get("summary") or "")
            tail = f"{summary}。" if summary else ""
            return {
                "action": "plan.accept",
                "trip_id": str(trip_id),
                "revision": result.get("revision"),
                "text": f"已确认修改，行程已经更新。{tail}",
            }
        if suggested:
            return confirm_suggestions(runtime, owner_id, trip_id, key, arrangement=arrangement)
        if STRONG_CONFIRM_RE.fullmatch(text):
            return {
                "action": "chat",
                "text": "现在没有待确认的路线改动。你可以先说“加上某个景点”或让我“推荐一下路线”，我会先把改动列出来，再回复“确认”后才写入行程。",
                "suggestions": [],
            }
        return {}

    if REJECT_RE.fullmatch(text) and proposal:
        try:
            commit_decision(
                runtime,
                owner_id,
                uuid.UUID(str(proposal.get("proposal_id") or "")),
                f"{key}-reject",
                "reject",
                int(proposal.get("base_revision") or 0),
                str(proposal.get("preview_ref") or ""),
                f'"{int(proposal.get("base_revision") or 0)}"',
            )
        except (TripError, ValueError):
            pass
        drop_pending_proposal(runtime, owner_id, trip_id, str(proposal.get("proposal_id") or ""))
        _clear_pending_fields(runtime, owner_id, trip_id, ("ask", "spoken"))
        return {"action": "plan.dismiss", "text": "好，这次行程调整先不提交，行程保持原样。"}

    if PLAN_SUMMARY_RE.search(text) and not REMOVE_RE.search(text):
        return {"action": "chat", "text": plan_summary_text(plan)}

    replace_request = parse_replace_request(text)
    if replace_request and not proposal:
        if replace_request.get("kind") == "replace":
            return replace_suggestions(
                runtime,
                owner_id,
                trip_id,
                key,
                names=[str(replace_request.get("replacement") or "")],
                target_name=str(replace_request.get("target") or ""),
                day=replace_request.get("day"),
                confirm=False,
            )
        return suggest_replacements(
            runtime,
            owner_id,
            trip_id,
            key,
            target_name=str(replace_request.get("target") or ""),
            day=replace_request.get("day"),
        )

    nearby_after = bool(NEARBY_AFTER_RE.search(text))
    removes, adds = ([], []) if nearby_after else _edit_requests(runtime, text)
    if removes or adds:
        # 用户点“全部加入”或回复“加上…”时，沿用规划建议里的天数和时段，避免全部堆到第 1 天 10:00。
        if adds and suggested:
            from app.services.itinerary_planner import match_suggestion

            for item in adds:
                hit = match_suggestion(suggested, str(item.get("name") or ""))
                if not hit:
                    continue
                full_name = str(hit.get("name") or "").strip()
                if full_name:
                    item["name"] = full_name
                try:
                    item["day"] = max(1, min(len(plan.get("dates") or []) or int(plan.get("days") or 1) or 1, int(hit.get("day") or 1)))
                except (TypeError, ValueError):
                    pass
                start = str(hit.get("start") or "").strip()
                if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start):
                    item["start"] = start
                    end = str(hit.get("end") or "").strip()
                    if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end) and _clock_minutes(end) > _clock_minutes(start):
                        item["end"] = end
                    else:
                        item["end"] = _format_clock(_clock_minutes(start) + _DEFAULT_SUGGESTION_MINUTES)
                place = str(hit.get("place") or "").strip()
                if place:
                    item["place"] = place
        # 有人同时说“把 A 换成 B”时，ADD_RE 和 REMOVE_RE 都会命中。
        remove_ids: list[str] = []
        removed_acts: list[dict] = []
        misses: list[str] = []
        for name in removes:
            hit = _match_activity(activities, name)
            if hit is None:
                misses.append(name)
                continue
            act_id = str(hit.get("id") or "")
            if act_id and act_id not in remove_ids:
                remove_ids.append(act_id)
                removed_acts.append(hit)
        new_adds: list[dict] = []
        add_names: list[str] = []
        for item in adds:
            name = str(item.get("name") or "").strip()
            if not name or _match_activity(activities, name):
                continue
            if name in add_names:
                continue
            new_adds.append({**item, "id": f"chat-{uuid.uuid4().hex[:8]}"})
            add_names.append(name)
        if not remove_ids and not new_adds:
            if misses:
                return {"action": "chat", "text": f"行程里没找到「{misses[0]}」。你可以先看看行程页里的活动名称，再告诉我要改哪一项。"}
            if adds:
                return {"action": "chat", "text": "这些地点已经在行程里了，不用重复加入。"}
            return {}
        goal: dict = {"keep_locks": True}
        if new_adds:
            goal["add_activities"] = new_adds
        if remove_ids:
            goal["remove_activity_ids"] = remove_ids
        from app.agents.planner.replan import KEEP_OTHERS_RE, apply_arrangement_to_goal, arrange_deterministic

        smart_change = str(getattr(runtime, "profile", "fixture")) == "live" or callable(getattr(runtime, "replan_model", None))
        keep_others = bool(KEEP_OTHERS_RE.search(text))
        if smart_change and not keep_others and (new_adds or remove_ids):
            if not isinstance(arrangement, dict):
                arrangement = arrange_deterministic(
                    runtime,
                    owner_id,
                    trip_id,
                    plan,
                    adds=new_adds,
                    remove_ids=remove_ids,
                    hint=text,
                    key=f"{key}-arrange",
                    activities=activities,
                )
            goal["policy"] = "reflow"
        if isinstance(arrangement, dict):
            kept = [item for item in activities if str(item.get("id") or "") not in set(remove_ids)]
            goal = apply_arrangement_to_goal(goal, kept, new_adds, arrangement)
        try:
            created = create_proposal(
                runtime,
                owner_id,
                trip_id,
                f"{key}-plan",
                {"base_revision": int(current["revision"]), "goal": goal},
            )
        except TripError as exc:
            return {"action": "chat", "text": _decision_error(exc.code)}
        if created.get("status") != "needs_confirmation":
            timing = created.get("timing") if isinstance(created.get("timing"), dict) else {}
            conflicts = [item for item in (timing.get("conflicts") or []) if isinstance(item, dict)]
            input_errors = [item for item in (timing.get("input_errors") or []) if isinstance(item, dict)]
            details = [str(item.get("message") or "") for item in [*input_errors, *conflicts] if item.get("message")]
            detail_text = "；".join(details[:3]) if details else _reason_text(created.get("reasons") or [])
            option_list = timing.get("options") or []
            hint_text = ""
            if option_list:
                option_hint = "；".join(str(item.get("summary")) for item in option_list if item.get("summary"))
                hint_text = f"可选方案：{option_hint}。"
            return {
                "action": "chat",
                "text": f"我试着把这次增删和现有行程一起重排，但暂时没能排开：{detail_text}。{hint_text}你可以告诉我可以调整哪一天或哪些活动，我再重新安排。",
            }
        summary = _summary_of(removed_acts, add_names)
        proposal = _store_proposal(runtime, owner_id, trip_id, created, summary)
        miss_note = f"（没找到「{'」「'.join(misses)}」，这部分没有改）" if misses else ""
        return {
            "action": "plan.propose",
            "proposal": proposal,
            "text": f"我在行程里{summary}{miss_note}。确认前正式计划不变，点“确认调整”或回复“确认”后生效。",
        }

    if RECOMMEND_RE.search(text) or nearby_after:
        city = str(plan.get("city") or "").strip()
        existing_names = [name for item in activities for name in _existing_names(item)]
        from app.services.itinerary_planner import (
            extract_day_hint,
            extract_interests,
            extract_origin,
            extract_radius_m,
            plan_itinerary,
            plan_itinerary_from_location,
        )

        interests = extract_interests(text, city)
        origin = extract_origin(text, city)
        if origin:
            planned = plan_itinerary_from_location(
                runtime,
                owner_id,
                city=city,
                origin=origin,
                dates=[str(item) for item in (plan.get("dates") or []) if str(item)],
                days=plan.get("days"),
                day=extract_day_hint(text),
                existing_names=existing_names,
                interests=interests,
                radius_m=extract_radius_m(text),
                key=f"{key}-planrec-near",
                trip_id=trip_id,
            )
        else:
            planned = plan_itinerary(
                runtime,
                owner_id,
                city=city,
                dates=[str(item) for item in (plan.get("dates") or []) if str(item)],
                days=plan.get("days"),
                existing_names=existing_names,
                interests=interests,
                key=f"{key}-planrec",
                trip_id=trip_id,
            )
        if planned.get("status") == "origin_not_found":
            return {"action": "chat", "text": str(planned.get("text") or ""), "suggestions": []}
        if planned.get("suggestions"):
            fresh = []
            for item in planned["suggestions"]:
                if _match_activity(activities, item["name"]):
                    continue
                if any(existing.get("name") == item["name"] for existing in fresh):
                    continue
                fresh.append(item)
            if fresh:
                fresh = align_suggestions_for_existing(fresh, activities, plan) or fresh
                _save_suggestions(runtime, owner_id, trip_id, fresh, replace_target=None)
                names_text = "、".join(str(item.get("name") or "") for item in fresh)
                add_spot = bool(ADD_SPOTS_RE.search(text))
                head = "给你挑了几处可以加到现有行程里的景点" if add_spot else "结合你的现有行程，推荐去这些地方"
                return {
                    "action": "chat",
                    "suggestions": fresh,
                    "replace_target": None,
                    "plan_days": [],
                    "text": f"{head}：{names_text}。勾选想去的景点后点“加入所选”，我会把选中的景点和原行程一起重新排好时间。",
                }
        suggestions = infer_suggestions(model_text or "", city)
        if not suggestions:
            suggestions = local_recommendations(city, existing_names)
        fresh = []
        for item in suggestions:
            if _match_activity(activities, item["name"]):
                continue
            if any(existing.get("name") == item["name"] for existing in fresh):
                continue
            fresh.append(item)
        if fresh:
            fresh = align_suggestions_for_existing(fresh, activities, plan) or fresh
            _save_suggestions(runtime, owner_id, trip_id, fresh, replace_target=None)
            names = "、".join(item["name"] for item in fresh)
            head = "给你挑了几处可以加到现有行程里的景点" if ADD_SPOTS_RE.search(text) else (f"结合你的{city}行程，推荐去这些地方" if city else "结合你的行程，推荐去这些地方")
            return {
                "action": "chat",
                "suggestions": fresh,
                "replace_target": None,
                "text": f"{head}：{names}。勾选想去的景点后点“加入所选”，我会把选中的景点和原行程一起重新排好时间。",
            }
    return {}


_CN_NUM_LIST = re.compile(r"^\s*(?:\d+\s*[.、)）]|[（(]\d+[)）]|[①-⑩]|[-*•·])\s*")
_BAD_SPOT_WORDS = (
    "推荐", "建议", "路线", "行程", "预算", "适合", "方案", "安排", "上午", "下午", "晚上", "早上", "中午",
    "一天", "两天", "三天", "一天", "第一天", "第二天", "第三天", "周末", "门票", "免费", "简介", "亮点",
    "理由", "注意", "交通", "住宿", "怎么", "可以", "可能", "如果", "因为", "所以", "这里", "那边",
)
_TRAILING_NOISE = re.compile(
    r"(?:全天游玩|全天|游玩|玩一天|玩半天|看梅花|看夜景|看树影|吃小吃|逛夜市|拍照|散步|可选|免费|正当时).*$"
)
_LEADING_NOISE = re.compile(
    r"^(?:第[一二三四五六七八九十\d]+天\s*)?(?:上午|下午|中午|晚上|傍晚|早上|清晨|夜里|夜间)?\s*(?:去|到|逛|看|游|玩|参观|打卡|体验|吃|喝|住|爬|坐|走)?\s*"
)


def _clean_spot(raw: str) -> str:
    """作用：把推荐文本里的一个片段收成地点名。
    输入：raw 为原始片段。
    输出：地点名或空串。
    """
    text = (raw or "").strip()
    text = _CN_NUM_LIST.sub("", text)
    text = re.sub(r"[（(][^）)]*[）)]", "", text)
    text = re.sub(r"(?:——|--|—|：|:).*$", "", text)
    text = text.strip(" 　\"“”'‘’「」《》【】[]，,。！？；;:：—-·")
    text = _LEADING_NOISE.sub("", text)
    text = _TRAILING_NOISE.sub("", text)
    text = re.split(r"[，,、]", text)[0].strip()
    text = re.split(r"(?:适合|可以|因为|交通|门票|开放|建议|推荐)", text)[0].strip()
    return text.strip(" 　\"“”'‘’「」《》【】[]，,。！？；;:：—-·")


def _valid_spot(name: str, city: str = "") -> bool:
    """作用：判断候选是否像具体景点名。
    输入：name 为候选名；city 为城市。
    输出：是否可用。
    """
    if not (2 <= len(name) <= 18) or not re.search(r"[\u4e00-\u9fff]", name):
        return False
    if re.fullmatch(r"[\d\s./\-年月日号周周末上下午今明后这那]+", name):
        return False
    if city and name in {city, _normalize_place(city)}:
        return False
    if any(word in name for word in _BAD_SPOT_WORDS):
        return False
    if re.search(r"(线|路线)$", name):
        return False
    if re.search(r"[A-Za-z]{6,}", name):
        return False
    return True


def infer_suggestions(reply: str, city: str = "") -> list[dict]:
    """作用：从模型给出的推荐回复里找出具体景点或路线站点名。
    输入：reply 为模型回复；city 为当前城市。
    输出：[{"name":..., "place":...}] 列表，最多 6 个。
    """
    names: list[str] = []

    def add(raw: str) -> None:
        spot = _clean_spot(raw)
        if spot and _valid_spot(spot, city) and spot not in names:
            names.append(spot)

    for raw_line in (reply or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        body = _CN_NUM_LIST.sub("", line).strip()
        if re.search(r"(?:→|➡|->|—>)", body):
            target = re.split(r"[：:]", body)[-1]
            for stop in re.split(r"\s*(?:→|➡|->|—>|>)\s*", target):
                add(stop)
            continue
        bolds = re.findall(r"\*\*([^*]{2,24})\*\*", body)
        if bolds:
            for bold in bolds:
                add(bold)
            continue
        quoted = re.findall(r"[「《“\"]([^」》”\"]{2,20})[」》”\"]", body)
        if quoted:
            for item in quoted:
                add(item)
            continue
        numbered = bool(_CN_NUM_LIST.match(line))
        if numbered:
            if re.search(r"[：:]", body):
                left, right = re.split(r"[：:]", body, 1)
                if re.search(r"(线|路线|方案)$", left.strip()):
                    add(right.split("，")[0])
                else:
                    add(left)
            else:
                add(body.split("——")[0].split("—")[0].split("，")[0])
            continue
        if re.search(r"[：:]", body):
            left, right = re.split(r"[：:]", body, 1)
            if re.search(r"(线|路线|方案)$", left.strip()):
                add(right.split("，")[0])
    return [{"name": name, "place": name} for name in names[:6]]
