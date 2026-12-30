"""对话里的高德只读查询：天气、地点、周边、详情和步行。"""
import re
import uuid

from app.services.pending_cards import merge_pending, read_pending
from app.services.trip_drafts import _CITY_NAMES, _find_dates
from app.services.train_chat import _cities_in_order, _clean_city

WEATHER_RE = re.compile(
    r"(天气|气温|温度|天气预报|多少度|几度|冷不冷|热不热|会下雨吗|会不会下雨|下不下雨|会不会下雪|下不下雪)"
)
NEARBY_RE = re.compile(r"(附近|周边|旁边)")
WALKING_RE = re.compile(r"(步行|走路|走过去|走到|步行过去)")
DETAIL_RE = re.compile(r"(详情|详细介绍|营业时间|几点开门|几点开|开放时间|门票|电话)")
POI_RE = re.compile(
    r"(在哪里|在哪|地址|位置|怎么去|怎么走|搜一下|搜搜|找一下|"
    r"查一下.{0,12}(?:景点|公园|博物馆|餐厅|美食|咖啡|商场|书店|古镇|寺庙|景区)|"
    r"(?:有哪些|有什么)(?:景点|美食|餐厅|公园|博物馆|咖啡|商场)|"
    r"(?:景点|公园|博物馆|餐厅|美食|咖啡店|商场)在哪)"
)
POI_ASK_RE = re.compile(r"^(?:请问)?(?:帮我)?(?:查一下|查查|搜一下|搜搜|找一下|看看|介绍一下)\s*[\u4e00-\u9fff]")
POI_NOT_PLACE_RE = re.compile(
    r"(行程|计划|安排|路线|预算|天气|气温|火车|高铁|动车|车次|酒店|住宿|宾馆|民宿|门票|攻略|手账|记录|几点|时间|日期|偏好|记忆|连接|订单|待办|余额)"
)
CANCEL_RE = re.compile(r"^(先不查了|不查了|取消|算了|不用了|先不用|不查)[。！!，,~～\s]*$")
PICK_RE = re.compile(r"(?:第\s*([一二三四五六七八九十\d]+)\s*(?:家|个|项|处)?|([一二三四五六七八九十\d]+)\s*(?:家|个|项|处))")
WALK_ROUTE_RE = re.compile(
    r"(?:从)?\s*([^，,。！？\s]{2,20}?)\s*(?:走到|步行到|步行去|到|去|→|->)\s*"
    r"([^，,。！？\s]{2,20}?)\s*(?:步行|走路|走过去|要多久|需要多久|多远|多长时间|几分钟|吗|？|$|[，,。！？])"
)
DISTANCE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(米|m|公里|千米|km)", re.IGNORECASE)
ROUTE_PLAN_RE = re.compile(r"(推荐.{0,4}路线|换个路线|换条路线|重新规划|规划.{0,6}(?:路线|行程)|怎么安排|怎么玩|怎么逛|附近转转|附近逛逛|接下来.{0,4}去哪)")
CATEGORY_WORDS = (
    "美食", "好吃", "餐厅", "吃饭", "咖啡", "小吃", "景点", "好玩", "公园", "博物馆",
    "商场", "超市", "书店", "古镇", "寺庙", "酒店", "宾馆", "厕所", "地铁", "停车",
)
CATEGORY_MAP = {
    "好吃": "美食",
    "吃饭": "餐厅",
    "好玩": "景点",
    "咖啡": "咖啡",
    "酒店": "酒店",
    "宾馆": "酒店",
}
_CN_ORDER = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _clean_city_keep(raw: str) -> str:
    """作用：把捕获的城市片段清理成城市名，保留“市”后缀以兼容行政区写法。
    输入：raw 为原始片段。
    输出：城市名或空串。
    """
    text = _clean_city(raw)
    if text:
        return text + "市" if raw.strip().endswith("市") and not text.endswith("市") else text
    cleaned = re.sub(r"[\s，,。！？；;：:]+", "", raw or "")
    cleaned = re.sub(r"^(?:从|由|在|去|到|至|查一下|查查|查|看看|看|帮我|帮|我|的)+", "", cleaned)
    if 2 <= len(cleaned) <= 8 and re.fullmatch(r"[\u4e00-\u9fff]+", cleaned):
        if not re.search(r"(天气|气温|温度|附近|周边|详情|地址|位置|怎么|多少|哪)", cleaned):
            return cleaned
    return ""


def _clean_place(text: str, city: str = "") -> str:
    """作用：去掉查询口气、城市名、日期和标点，留下地点关键词。
    输入：text 为原句；city 为已知城市。
    输出：关键词或空串。
    """
    value = re.sub(
        r"(?:查一下|查查|搜一下|搜搜|找一下|看看|看一下|帮我查|帮我找|请问|想知道|在哪里|在哪|的地址|地址|位置|详情|怎么去|怎么走|附近有什么|附近|周边|旁边|有哪些|有什么|哪些)",
        " ",
        text or "",
    )
    value = re.sub(r"(?:\d{4}[年./\-])?\d{1,2}[月./\-]\d{1,2}[日号]?|今天|明天|后天|昨天|大后天|周末|上午|下午|晚上", " ", value)
    cleaned = re.sub(r"[\s，,。！？；;：:、\"“”'']+", "", value)
    for name in list(_CITY_NAMES) + ([city] if city else []):
        if name:
            cleaned = cleaned.replace(name, "")
            if name.endswith("市"):
                cleaned = cleaned.replace(name[:-1], "")
    if city:
        cleaned = cleaned.replace(city, "")
    cleaned = re.sub(r"^(?:从|去|到|至|在|的|有|有没有|什么|哪些)+", "", cleaned)
    cleaned = re.sub(r"(?:的|呢|吗|吧|啊|呀|里|上|中)+$", "", cleaned)
    if cleaned in {"景点", "美食", "餐厅", "咖啡", "咖啡店", "公园", "博物馆", "商场", "小吃"}:
        return cleaned  # 允许“扬州有哪些景点”这类类别搜索
    if len(cleaned) < 2 or cleaned in {"这个", "那个", "这里", "那里", "哪里", "地方"}:
        return ""
    return cleaned


def _extract_city(text: str, plan_city: str = "") -> str:
    """作用：从原话里找城市名，找不到时回退当前行程城市。
    输入：text 为原话；plan_city 为当前行程城市。
    输出：城市名或空串。
    """
    found = _cities_in_order(text or "", plan_city)
    if found:
        return found[0]
    probe = re.sub(r"(?:请问|帮我查|帮我找|查一下|查查|看看|看一下|想知道|搜一下|找一下)", " ", text or "")
    probe = re.sub(
        r"(?:\d{4}[年./\-])?\d{1,2}[月./\-]\d{1,2}[日号]?|今天|明天|后天|昨天|大后天|周末|上午|下午|晚上|中午|早上",
        " ",
        probe,
    )
    explicit = re.search(r"([\u4e00-\u9fff]{2,5}?市)(?!场|民|区)", probe)
    if explicit:
        city = _clean_city_keep(explicit.group(1))
        if city and not re.search(r"(天气|附近|详情|地址|位置|怎么|多少|哪)", city):
            return city
    match = re.search(
        r"([\u4e00-\u9fff]{2,5}?市?)(?:的)?(?:天气|气温|温度|预报|附近|周边|景点|公园|博物馆|餐厅|美食)",
        probe,
    )
    if match:
        city = _clean_city_keep(match.group(1))
        if city:
            return city
    if plan_city:
        return plan_city
    return ""


def _city_variants(city: str) -> list[str]:
    """作用：同一城市在 fixture 和 live 里可能需要带或去“市”后缀。
    输入：city 为城市名。
    输出：候选列表，去重保序。
    """
    values = [city]
    if city and city.endswith("市") and len(city) > 2:
        values.append(city[:-1])
    elif city:
        values.append(city + "市")
    return [item for item in values if item]


def _lookup(runtime, owner_id, key: str, operation: str, params: dict, tag: str) -> tuple[dict | None, str | None]:
    """作用：通过工具网关执行一次高德只读查询。
    输入：runtime、owner_id、key、operation、params、tag。
    输出：(结果, None) 或 (None, 失败文案)。
    """
    from app.services.trips import TripError
    from app.tools.gateway import lookup

    try:
        result = lookup(
            runtime,
            owner_id,
            {"operation": operation, "params": params},
            f"{key}-amap-{tag}-{uuid.uuid4().hex[:8]}",
        )
        return result, None
    except TripError as exc:
        if exc.code == "TOOL_BLOCKED":
            return None, "高德查询当前被安全策略拦截，没有发起请求。"
        return None, "高德查询没有成功，没有拿到结果；行程没有被改动。"


def _status_message(result: dict, label: str) -> str:
    """作用：把网关的非成功状态转成对话提示。
    输入：result 为统一查询结果；label 为业务名称。
    输出：提示文案；状态可继续处理时为空串。
    """
    status = str(result.get("status") or "")
    if status == "not_connected":
        return "高德地图服务还没有配置好，暂时不能查询。请检查服务端地图密钥和高德开关。"
    if status == "rate_limited":
        return f"{label}查询现在被限流了，请稍后再试；行程不会被改动。"
    if status == "timeout":
        return f"{label}查询超时了，没有拿到实时结果，请稍后再试。"
    return ""


def _clear_amap_pending(runtime, owner_id, pending_key, pending: dict) -> None:
    """作用：查询完成或取消后清掉高德追问状态。
    输入：runtime、owner_id、pending_key、pending。
    输出：无。
    """
    if "amap" not in pending and "amap_ask" not in pending:
        return
    after = dict(pending)
    after.pop("amap", None)
    after.pop("amap_ask", None)
    merge_pending(runtime, owner_id, pending_key, pending, after)


def _save_amap_pending(runtime, owner_id, pending_key, pending: dict, amap: dict, ask: str) -> None:
    """作用：保存高德查询上下文和当前缺失字段。
    输入：runtime、owner_id、pending_key、pending、amap、ask。
    输出：无。
    """
    after = dict(pending)
    after["amap"] = amap
    after["amap_ask"] = ask
    merge_pending(runtime, owner_id, pending_key, pending, after)


def _parse_pick(text: str, options: list[dict]) -> dict | None:
    """作用：按名称或序号从上次结果里挑一个地点。
    输入：text 为用户原话；options 为候选地点。
    输出：命中的地点；没有命中为空。
    """
    for item in options or []:
        name = str(item.get("name") or "").strip()
        if name and name in (text or ""):
            return item
    match = PICK_RE.search(text or "")
    if not match:
        return None
    token = match.group(1) or match.group(2)
    index = _CN_ORDER.get(token)
    if index is None:
        try:
            index = int(token)
        except ValueError:
            return None
    if 1 <= index <= len(options or []):
        return options[index - 1]
    return None


def _parse_nearby_center(text: str, city: str) -> str:
    """作用：取出“X 附近”里的中心地点名称。
    输入：text 为原话；city 为已知城市。
    输出：中心地点名或空串。
    """
    parts = NEARBY_RE.split(text or "", maxsplit=1)
    before = parts[0] if parts else ""
    city_names = list(_CITY_NAMES) + ([city] if city else [])
    for name in city_names:
        if name:
            before = before.replace(name, "")
            if name.endswith("市"):
                before = before.replace(name[:-1], "")
    before = re.sub(
        r"(?:查一下|查查|搜一下|找一下|看看|看一下|帮我查|帮我找|请问|想知道|有没有|有什么|从|在|去|到|的|里|上|周边|旁边|附近)",
        " ",
        before,
    )
    cleaned = re.sub(r"[\s，,。！？；;：:、]+", "", before)
    if len(cleaned) < 2 or cleaned in {"这里", "那里", "这", "那", "附近", "周边", "我", "我们"}:
        return ""
    return cleaned


def _parse_nearby_category(text: str) -> str:
    """作用：从“附近有什么好吃的”里取类别词。
    输入：text 为原话。
    输出：类别词或空串。
    """
    for word in CATEGORY_WORDS:
        if word in (text or ""):
            return CATEGORY_MAP.get(word, word)
    return ""


def _parse_radius(text: str) -> int:
    """作用：解析“500 米”“两公里”这样的搜索半径。
    输入：text 为原话。
    输出：限制在 100 到 2000 米的半径，默认 500。
    """
    match = DISTANCE_RE.search(text or "")
    if not match:
        return 500
    value = float(match.group(1))
    unit = match.group(2).lower()
    meters = int(value * 1000) if unit in {"公里", "千米", "km"} else int(value)
    return max(100, min(2000, meters))


def _parse_walking(text: str, city: str) -> tuple[str, str]:
    """作用：解析“从 A 走到 B”中的起点和终点。
    输入：text 为原话；city 为已知城市。
    输出：(起点, 终点)，缺失时为空串。
    """
    value = re.sub(r"(要多久|需要多久|多远|多长时间|几分钟|吗|？|\?)+$", "", (text or "").strip())
    value = re.sub(r"^(?:请问|帮我|查一下|看看)+", "", value)
    match = WALK_ROUTE_RE.search(value)
    if not match:
        return "", ""
    origin = _clean_place(match.group(1), city)
    destination = _clean_place(match.group(2), city)
    if not origin or not destination or origin == destination:
        return "", ""
    return origin, destination


def _format_weather(result: dict, city: str, date: str) -> str:
    """作用：把天气结果整理成对话文本。
    输入：result 为网关结果；city、date 为查询条件。
    输出：中文回执。
    """
    status = str(result.get("status") or "")
    warn = _status_message(result, "天气")
    if warn:
        return warn
    if status == "empty":
        return f"没有查到 {city} {date} 的天气预报。天气预报通常只覆盖未来几天，可以换个日期。"
    if status != "ok":
        return "这次天气查询暂时不可用，没有拿到实时天气；行程没有被改动，可以稍后再试。"
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    if not items:
        return f"没有查到 {city} {date} 的天气。"
    item = items[0]
    name = str(item.get("city") or city)
    text = str(item.get("text") or "天气未知")
    report = str(item.get("reporttime") or "")
    tail = f"（更新时间 {report}）" if report else ""
    return f"{name} {date} 天气：{text}{tail}。数据来自高德天气，只读查询。"


def _format_poi(result: dict, city: str, keywords: str) -> str:
    """作用：把地点列表整理成对话文本。
    输入：result 为网关结果；city、keywords 为查询条件。
    输出：中文回执。
    """
    status = str(result.get("status") or "")
    warn = _status_message(result, "地点")
    if warn:
        return warn
    if status == "empty":
        return f"在 {city or '这条线索'} 没有找到“{keywords}”。可以换个关键词或确认一下城市。"
    if status != "ok":
        return "这次地点查询暂时不可用，没有拿到地点结果；行程没有被改动，可以稍后再试。"
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    if not items:
        return f"没有找到“{keywords}”。"
    lines = [f"{city + ' ' if city else ''}“{keywords}”查到这些地点（只读）："]
    for index, item in enumerate(items[:5], start=1):
        name = str(item.get("name") or "地点待核实")
        address = str(item.get("address") or "")
        area = str(item.get("city") or "")
        where = " ".join(part for part in (area, address) if part)
        lines.append(f"{index}. {name}" + (f"　{where}" if where else ""))
    lines.append("可以说“看看第 1 个的详情”或“第 1 个附近有什么”。")
    return "\n".join(lines)


def _format_detail(result: dict, name_hint: str) -> str:
    """作用：把地点详情整理成对话文本。
    输入：result 为网关结果；name_hint 为地点名。
    输出：中文回执。
    """
    status = str(result.get("status") or "")
    warn = _status_message(result, "地点详情")
    if warn:
        return warn
    if status == "empty":
        return f"没有查到 {name_hint or '这个地点'} 的详情。"
    if status not in {"ok", "partial"}:
        return "这次地点详情查询暂时不可用，没有拿到结果；行程没有被改动。"
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    if not items:
        return f"没有查到 {name_hint or '这个地点'} 的详情。"
    item = items[0]
    name = str(item.get("name") or name_hint or "地点")
    parts = [f"{name} 的详情（高德只读）："]
    where = " ".join(str(part) for part in (item.get("city"), item.get("address")) if part)
    if where:
        parts.append(f"位置：{where}")
    hours = item.get("open_hours")
    if hours:
        parts.append(f"营业时间：{hours}")
    elif status == "partial":
        parts.append("营业时间暂时没有拿到，不能保证现在可以入场。")
    if item.get("location"):
        parts.append(f"坐标（GCJ-02）：{item.get('location')}")
    return "\n".join(parts)


def _format_nearby(result: dict, center: str, category: str) -> str:
    """作用：把周边结果整理成对话文本。
    输入：result 为网关结果；center、category 为查询条件。
    输出：中文回执。
    """
    status = str(result.get("status") or "")
    warn = _status_message(result, "周边")
    if warn:
        return warn
    label = f"{center} 附近{('的' + category) if category else ''}"
    if status == "empty":
        return f"没有查到 {label} 的地点。可以换个中心地点或类别。"
    if status != "ok":
        return "这次周边查询暂时不可用，没有拿到结果；行程没有被改动。"
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    if not items:
        return f"没有查到 {label} 的地点。"
    lines = [f"{label}（高德只读）："]
    for index, item in enumerate(items[:6], start=1):
        name = str(item.get("name") or "地点待核实")
        distance = item.get("distance_m")
        distance_text = f"约 {distance} 米" if isinstance(distance, int) else ""
        address = str(item.get("address") or "")
        extra = "　".join(part for part in (distance_text, address) if part)
        lines.append(f"{index}. {name}" + (f"　{extra}" if extra else ""))
    return "\n".join(lines)


def _format_walking(result: dict, origin: str, destination: str) -> str:
    """作用：把步行路线整理成对话文本。
    输入：result 为网关结果；origin、destination 为起终点。
    输出：中文回执。
    """
    status = str(result.get("status") or "")
    warn = _status_message(result, "步行")
    if warn:
        return warn
    if status == "empty":
        return f"没有查到从 {origin} 到 {destination} 的步行路线。"
    if status not in {"ok", "partial"}:
        return "这次步行查询暂时不可用，没有拿到路线；行程没有被改动。"
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    if not items:
        return f"没有查到从 {origin} 到 {destination} 的步行路线。"
    item = items[0]
    distance = item.get("distance_m")
    duration = item.get("duration_s")
    if status == "partial" or not isinstance(duration, int):
        distance_text = f"距离约 {distance} 米，" if isinstance(distance, int) else ""
        return f"从 {origin} 到 {destination} {distance_text}步行时长暂时没有拿到，不能凭空估算。"
    minutes = max(1, round(duration / 60)) if duration > 0 else 0
    distance_text = f"，距离约 {distance} 米" if isinstance(distance, int) else ""
    return f"从 {origin} 到 {destination} 步行约 {minutes} 分钟{distance_text}。以上是高德步行估算，仅供参考。"


def handle_amap_chat(runtime, owner_id, pending_key, spoken: str, key: str, plan: dict | None = None) -> dict:
    """作用：处理对话里的高德天气、地点、周边、详情和步行查询。
    输入：runtime、owner_id、pending_key、spoken、key、plan 为当前计划。
    输出：含 action、text、amap 的结果字典；不是高德查询时为空字典。
    """
    from app.agents.companion.service import now_of
    from app.services.trip_drafts import looks_like_create

    text = (spoken or "").strip()
    pending = read_pending(runtime, owner_id, pending_key) or {}
    saved = pending.get("amap") if isinstance(pending.get("amap"), dict) else None
    ask = str(pending.get("amap_ask") or "")
    weather_hit = bool(WEATHER_RE.search(text))
    # “今天天气真好”这类手账陈述不当作天气查询
    if (
        weather_hit
        and re.search(r"(天气|气温|温度)[^。！？]{0,4}(真好|很好|不错|很美|太好了|舒服|好热|好冷|太热|太冷)", text)
        and not re.search(r"[?？吗呢]", text)
    ):
        weather_hit = False
    nearby_hit = bool(NEARBY_RE.search(text))
    if nearby_hit and ROUTE_PLAN_RE.search(text):
        nearby_hit = False  # 路线重规划交给行程规划器，不当作普通“附近有什么”查询
    walking_hit = bool(WALKING_RE.search(text))
    detail_hit = bool(DETAIL_RE.search(text))
    poi_hit = bool(POI_RE.search(text)) or (
        bool(POI_ASK_RE.search(text)) and not POI_NOT_PLACE_RE.search(text)
    )
    explicit_op = ""
    if weather_hit:
        explicit_op = "weather"
    elif nearby_hit:
        explicit_op = "nearby"
    elif walking_hit:
        explicit_op = "walking"
    elif (detail_hit or (saved or {}).get("options") and re.search(r"第\s*[一二三四五六七八九十\d]+\s*(?:家|个|项|处)?", text)) and (saved or {}).get("options"):
        explicit_op = "detail"
    elif poi_hit:
        explicit_op = "poi"
    if not explicit_op and not ask:
        return {}
    if ask and looks_like_create(text) and not explicit_op:
        _clear_amap_pending(runtime, owner_id, pending_key, pending)
        return {}
    if ask and CANCEL_RE.fullmatch(text or ""):
        _clear_amap_pending(runtime, owner_id, pending_key, pending)
        return {"action": "chat", "text": "好，这次不查高德了，行程没有被改动。", "amap": {}}

    op = explicit_op or str((saved or {}).get("op") or "")
    if op not in {"weather", "poi", "nearby", "detail", "walking"}:
        return {}
    amap = dict(saved or {})
    amap["op"] = op
    options = [item for item in amap.get("options") or [] if isinstance(item, dict)]
    today = now_of(runtime).date()
    plan_city = str((plan or {}).get("city") or "").strip()
    city = _extract_city(text, "") if (explicit_op or not ask or ask.endswith("city")) else ""
    if not city:
        city = str(amap.get("city") or "")
    if not city:
        city = plan_city
    if city and op in {"weather", "poi", "nearby", "walking"}:
        amap["city"] = city

    # ---------- 天气 ----------
    if op == "weather":
        dates = _find_dates(text, today)
        if dates:
            amap["dates"] = dates[:3]
        if amap.get("dates"):
            date_value = str(amap["dates"][0])
        else:
            date_value = today.isoformat()
            amap["dates"] = [date_value]
        if not city and ask == "weather_city":
            city = _extract_city(text, "") or _clean_city_keep(text)
        if city:
            amap["city"] = city
        if not amap.get("city"):
            if ask == "weather_city":
                _clear_amap_pending(runtime, owner_id, pending_key, pending)
                return {}
            _save_amap_pending(runtime, owner_id, pending_key, pending, amap, "weather_city")
            return {"action": "amap.ask", "text": "想查哪座城市的天气？直接告诉我城市名就好，例如“扬州”。", "amap": amap}
        _clear_amap_pending(runtime, owner_id, pending_key, pending)
        outputs = []
        last_result = None
        for day in amap.get("dates") or [today.isoformat()]:
            params = {"city": str(amap["city"]), "date": str(day), "extensions": "all"}
            result, failure = _lookup(runtime, owner_id, key, "weather", params, "weather")
            if failure:
                return {"action": "amap.weather", "text": failure, "amap": {"status": "error", **params}}
            assert result is not None
            last_result = result
            if str(result.get("status")) == "unavailable" and "WRONG_CITY" in (result.get("warnings") or []):
                for variant in _city_variants(str(amap["city"]))[1:]:
                    alt, _alt_failure = _lookup(
                        runtime, owner_id, key, "weather", {**params, "city": variant}, "weather"
                    )
                    if alt is not None and alt.get("status") == "ok":
                        result = alt
                        break
            outputs.append(_format_weather(result, str(amap["city"]), str(day)))
        payload = {
            "status": str((last_result or {}).get("status") or ""),
            "city": str(amap["city"]),
            "dates": amap.get("dates") or [],
            "items": (last_result or {}).get("items") or [],
        }
        return {"action": "amap.weather", "text": "\n".join(outputs), "amap": payload}

    # ---------- 地点与周边、详情、步行的地点解析 ----------
    if op == "poi":
        keyword_city = _extract_city(text, "")
        if keyword_city and not amap.get("city"):
            city = keyword_city
        if city:
            amap["city"] = city
        keywords = _clean_place(text, str(amap.get("city") or ""))
        if ask == "poi_keyword":
            if not keywords:
                keywords = _clean_city_keep(text)
            if keywords and not re.search(r"(天气|附近)", keywords):
                amap["keywords"] = keywords
        elif keywords:
            amap["keywords"] = keywords
        if not amap.get("city") and ask != "poi_keyword":
            if ask == "poi_city":
                _clear_amap_pending(runtime, owner_id, pending_key, pending)
                return {}
            _save_amap_pending(runtime, owner_id, pending_key, pending, amap, "poi_city")
            return {"action": "amap.ask", "text": "想查哪座城市的地点？也可以直接说“扬州瘦西湖在哪里”。", "amap": amap}
        if not amap.get("keywords"):
            if ask == "poi_keyword":
                _clear_amap_pending(runtime, owner_id, pending_key, pending)
                return {}
            _save_amap_pending(runtime, owner_id, pending_key, pending, amap, "poi_keyword")
            return {"action": "amap.ask", "text": "想找什么地点？告诉我名字就好，例如“瘦西湖”。", "amap": amap}
        params = {
            "keywords": str(amap["keywords"]),
            "region": str(amap.get("city") or ""),
            "city_limit": True,
        }
        result, failure = _lookup(runtime, owner_id, key, "poi", params, "poi")
        if failure:
            return {"action": "amap.poi", "text": failure, "amap": {"status": "error", **params}}
        assert result is not None
        items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
        if items:
            amap["options"] = items[:5]
        _save_amap_pending(runtime, owner_id, pending_key, pending, amap, "")
        payload = {
            "status": str(result.get("status") or ""),
            "city": str(amap.get("city") or ""),
            "keywords": str(amap.get("keywords") or ""),
            "items": items,
            "warnings": result.get("warnings") or [],
        }
        return {"action": "amap.poi", "text": _format_poi(result, str(amap.get("city") or ""), str(amap.get("keywords") or "")), "amap": payload}

    if op == "detail":
        picked = _parse_pick(text, options)
        if picked is None and ask == "detail_pick":
            for item in options:
                name = str(item.get("name") or "")
                if name and (name in text or text in name):
                    picked = item
                    break
        if picked is None and not options:
            keyword_city = _extract_city(text, "")
            if keyword_city:
                amap["city"] = keyword_city
                city = keyword_city
            if not city:
                city = plan_city
            if city:
                amap["city"] = city
            keywords = _clean_place(text, str(amap.get("city") or ""))
            if keywords and city:
                poi_params = {"keywords": keywords, "region": city, "city_limit": True}
                poi_result, failure = _lookup(runtime, owner_id, key, "poi", poi_params, "poi")
                if failure:
                    return {"action": "amap.detail", "text": failure, "amap": {"status": "error", **poi_params}}
                assert poi_result is not None
                found = [item for item in (poi_result.get("items") or []) if isinstance(item, dict)]
                if found:
                    picked = found[0]
                    amap["options"] = found[:5]
        if picked is None:
            if ask == "detail_pick":
                _clear_amap_pending(runtime, owner_id, pending_key, pending)
                return {}
            _save_amap_pending(runtime, owner_id, pending_key, pending, amap, "detail_pick")
            return {"action": "amap.ask", "text": "想看哪个地点的详情？可以说“看看第 1 个”，或者直接说地点名字。", "amap": amap}
        place_id = str(picked.get("id") or "")
        place_name = str(picked.get("name") or "")
        if not place_id:
            return {"action": "amap.detail", "text": "这个地点缺少编号，暂时查不到详情。", "amap": {"status": "error", "name": place_name}}
        _clear_amap_pending(runtime, owner_id, pending_key, pending)
        params = {"id": place_id}
        result, failure = _lookup(runtime, owner_id, key, "detail", params, "detail")
        if failure:
            return {"action": "amap.detail", "text": failure, "amap": {"status": "error", **params}}
        assert result is not None
        payload = {
            "status": str(result.get("status") or ""),
            "id": place_id,
            "name": place_name,
            "items": result.get("items") or [],
            "warnings": result.get("warnings") or [],
        }
        return {"action": "amap.detail", "text": _format_detail(result, place_name), "amap": payload}

    if op == "nearby":
        preset_center = _parse_pick(text, options) if options else None
        center_from_text = _parse_nearby_center(text, str(amap.get("city") or ""))
        if preset_center is not None:
            center_from_text = str(preset_center.get("name") or "")  # “第 1 个附近”直接沿用上次列表
        if center_from_text:
            amap["center"] = center_from_text
        if ask == "nearby_center" and not center_from_text and preset_center is None:
            guess = _clean_city_keep(text)
            if guess:
                amap["center"] = guess
                center_from_text = guess
        if ask == "nearby_city" and city:
            amap["city"] = city
        category = _parse_nearby_category(text)
        if category:
            amap["category"] = category
        if not amap.get("city"):
            if ask == "nearby_city":
                _clear_amap_pending(runtime, owner_id, pending_key, pending)
                return {}
            _save_amap_pending(runtime, owner_id, pending_key, pending, amap, "nearby_city")
            return {"action": "amap.ask", "text": "想查哪座城市里的附近？告诉城市和中心地点，例如“扬州瘦西湖附近”。", "amap": amap}
        if not amap.get("center") and not amap.get("options") and ask != "nearby_center":
            _save_amap_pending(runtime, owner_id, pending_key, pending, amap, "nearby_center")
            return {"action": "amap.ask", "text": "以哪个地点为中心查附近？直接告诉我地点名就好。", "amap": amap}
        if not amap.get("center") and not amap.get("options") and ask == "nearby_center":
            _clear_amap_pending(runtime, owner_id, pending_key, pending)
            return {}
        center_name = str(amap.get("center") or "")
        center_item = preset_center
        if center_item is None:
            for item in options:
                if center_name and str(item.get("name") or "") == center_name:
                    center_item = item
                    break
        if center_item is None and not center_name and options:
            center_item = options[0]
            center_name = str(center_item.get("name") or "")
        if center_item is None and center_name:
            poi_params = {"keywords": center_name, "region": str(amap.get("city") or ""), "city_limit": True}
            poi_result, failure = _lookup(runtime, owner_id, key, "poi", poi_params, "poi")
            if failure:
                return {"action": "amap.nearby", "text": failure, "amap": {"status": "error", **poi_params}}
            assert poi_result is not None
            found = [item for item in (poi_result.get("items") or []) if isinstance(item, dict)]
            if not found:
                return {"action": "amap.nearby", "text": f"在 {amap.get('city')} 没有找到中心地点“{center_name}”，可以换个地点名。", "amap": {"status": "empty", "center": center_name}}
            center_item = found[0]
            center_name = str(center_item.get("name") or center_name)
            amap["options"] = found[:5]
        if center_item is None:
            _save_amap_pending(runtime, owner_id, pending_key, pending, amap, "nearby_center")
            return {"action": "amap.ask", "text": "以哪个地点为中心查附近？直接告诉我地点名就好。", "amap": amap}
        amap["center"] = center_name
        radius = _parse_radius(text)
        amap["radius"] = radius
        params = {
            "place_ref": str(center_item.get("id") or ""),
            "radius": radius,
            "keywords": str(amap.get("category") or ""),
        }
        if center_item.get("location"):
            params["location"] = str(center_item.get("location"))
        if str(runtime.profile) == "live" and not params.get("location"):
            return {"action": "amap.nearby", "text": f"没有拿到“{center_name}”的坐标，暂时查不了附近。", "amap": {"status": "error", "center": center_name}}
        _clear_amap_pending(runtime, owner_id, pending_key, pending)
        result, failure = _lookup(runtime, owner_id, key, "nearby", params, "nearby")
        if failure:
            return {"action": "amap.nearby", "text": failure, "amap": {"status": "error", **params}}
        assert result is not None
        payload = {
            "status": str(result.get("status") or ""),
            "center": center_name,
            "radius": radius,
            "category": str(amap.get("category") or ""),
            "items": result.get("items") or [],
            "warnings": result.get("warnings") or [],
        }
        return {
            "action": "amap.nearby",
            "text": _format_nearby(result, center_name, str(amap.get("category") or "")),
            "amap": payload,
        }

    if op == "walking":
        origin, destination = _parse_walking(text, str(amap.get("city") or ""))
        if origin:
            amap["origin"] = origin
        if destination:
            amap["destination"] = destination
        if ask == "walking_route" and not origin and not destination:
            origin_names = re.split(r"(?:到|去|→|->|至)", text or "", maxsplit=1)
            if len(origin_names) == 2:
                amap["origin"] = _clean_place(origin_names[0], str(amap.get("city") or ""))
                amap["destination"] = _clean_place(origin_names[1], str(amap.get("city") or ""))
        if ask == "walking_city" and city:
            amap["city"] = city
        if not amap.get("city"):
            if ask == "walking_city":
                _clear_amap_pending(runtime, owner_id, pending_key, pending)
                return {}
            _save_amap_pending(runtime, owner_id, pending_key, pending, amap, "walking_city")
            return {"action": "amap.ask", "text": "这两处在哪座城市？也可以直接说“从扬州瘦西湖走到大明寺要多久”。", "amap": amap}
        if not amap.get("origin") or not amap.get("destination"):
            if ask == "walking_route" and (origin or destination):
                pass  # 这一轮补上了一个端点，继续追问另一个
            elif ask == "walking_route":
                _clear_amap_pending(runtime, owner_id, pending_key, pending)
                return {}
            _save_amap_pending(runtime, owner_id, pending_key, pending, amap, "walking_route")
            return {"action": "amap.ask", "text": "想查从哪里走到哪里？可以说“从瘦西湖走到大明寺”。", "amap": amap}
        resolved: list[dict] = []
        for place_name in (str(amap["origin"]), str(amap["destination"])):
            found_item = None
            for item in options:
                if str(item.get("name") or "") == place_name:
                    found_item = item
                    break
            if found_item is None:
                poi_params = {"keywords": place_name, "region": str(amap.get("city") or ""), "city_limit": True}
                poi_result, failure = _lookup(runtime, owner_id, key, "poi", poi_params, "poi")
                if failure:
                    return {"action": "amap.walking", "text": failure, "amap": {"status": "error", **poi_params}}
                assert poi_result is not None
                found = [item for item in (poi_result.get("items") or []) if isinstance(item, dict)]
                if not found:
                    return {
                        "action": "amap.walking",
                        "text": f"在 {amap.get('city')} 没有找到“{place_name}”，可以换个更准确的地点名。",
                        "amap": {"status": "empty", "place": place_name},
                    }
                found_item = found[0]
            resolved.append(found_item)
        start_item, end_item = resolved
        start_name = str(start_item.get("name") or amap["origin"])
        end_name = str(end_item.get("name") or amap["destination"])
        if str(runtime.profile) == "live" and (not start_item.get("location") or not end_item.get("location")):
            return {"action": "amap.walking", "text": "起终点坐标没有拿全，暂时查不了步行路线。", "amap": {"status": "error"}}
        params = {
            "origin_ref": str(start_item.get("id") or ""),
            "destination_ref": str(end_item.get("id") or ""),
        }
        if start_item.get("location"):
            params["origin"] = str(start_item.get("location"))
        if end_item.get("location"):
            params["destination"] = str(end_item.get("location"))
        _clear_amap_pending(runtime, owner_id, pending_key, pending)
        result, failure = _lookup(runtime, owner_id, key, "walking", params, "walking")
        if failure:
            return {"action": "amap.walking", "text": failure, "amap": {"status": "error", **params}}
        assert result is not None
        payload = {
            "status": str(result.get("status") or ""),
            "origin": start_name,
            "destination": end_name,
            "items": result.get("items") or [],
            "warnings": result.get("warnings") or [],
        }
        return {
            "action": "amap.walking",
            "text": _format_walking(result, start_name, end_name),
            "amap": payload,
        }

    return {}
