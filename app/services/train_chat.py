"""对话里的火车查询：解析出发地、目的地和日期，通过工具网关调用途牛只读查询。"""
import re
import uuid

from app.services.pending_cards import merge_pending, read_pending
from app.services.trip_drafts import _CITY_NAMES, _find_dates, _normalize_place

TRAIN_RE = re.compile(
    r"(火车|高铁|动车|列车|车次|火车票)"
    r"|(?:查|看看|看一下|看下|买|订|问|找|搜|有没有|余票|哪班).{0,10}(?<!旧)车票"
    r"|(?<!旧)车票.{0,6}(?:查|班次|价格|多少钱|余票|有没有)"
    r"|从[\u4e00-\u9fff]{2,8}(?:到|去)[\u4e00-\u9fff]{2,8}的?车票"
)
ROUTE_RE = re.compile(
    r"(?:从|由)?\s*([\u4e00-\u9fff]{2,6}?)\s*(?:到|去|至|→|->|—|-)\s*"
    r"([\u4e00-\u9fff]{2,6}?)(?=的|有|火|高|动|列|车|票|，|,|。|！|？|\s|$)"
)
TO_ONLY_RE = re.compile(r"(?:去|到|至)\s*([\u4e00-\u9fff]{2,6}?)(?:的)?(?:火车|高铁|动车|列车|车次|车票)")
FROM_ONLY_RE = re.compile(r"([\u4e00-\u9fff]{2,6}?)(?:出发|发车|走)(?:的)?(?:火车|高铁|动车|列车|车次|车票)")
BLOCK_WORDS = {
    "今天", "明天", "后天", "昨天", "这周末", "周末", "上午", "下午", "晚上", "最早", "最晚", "有没有",
    "帮我查", "查一下", "看一下", "我们", "我想", "人", "一起", "出发", "到达", "往返", "单程", "直达",
    "中转", "换乘", "车次", "火车", "高铁", "动车", "列车", "车票", "城市", "地方",
}


def _clean_city(raw: str) -> str:
    """作用：把正则捕获的城市片段清理成城市名。
    输入：raw 为原始片段。
    输出：城市名或空串。
    """
    text = re.sub(r"[\s，,。！？；;：:]+", "", raw or "")
    text = re.sub(r"^(?:从|由|在|去|到|至|坐|乘|查一下|查|看看|看|帮我|帮|我|的)+", "", text)
    text = re.sub(r"^(?:[年月日号]|今天|明天|后天|昨天|大后天|上午|下午|晚上|中午|早上)+", "", text)
    text = re.sub(r"(?:出发|发车|的|火车|高铁|动车|列车|车次|车票|票)+$", "", text)
    for name in _CITY_NAMES:
        if text.endswith(name):
            text = name
            break
    if text.endswith("市") and len(text) > 2:
        text = text[:-1]
    if len(text) < 2 or len(text) > 8 or text in BLOCK_WORDS:
        return ""
    if not re.fullmatch(r"[\u4e00-\u9fff]+", text):
        return ""
    if re.search(r"(今天|明天|后天|昨天|周末|星期|礼拜|上午|下午|晚上|预算|几个|多少|哪里|哪儿|什么)", text):
        return ""
    return text


def _cities_in_order(text: str, plan_city: str = "") -> list[str]:
    """作用：按出现顺序找出原话里的城市名。
    输入：text 为用户原话；plan_city 为当前行程城市。
    输出：去重后的城市名列表。
    """
    candidates = list(_CITY_NAMES) + ([plan_city] if plan_city else [])
    hits: list[tuple[int, str]] = []
    for name in candidates:
        if not name:
            continue
        start = 0
        while True:
            index = text.find(name, start)
            if index < 0:
                break
            # 避免“苏州河”这种景点名被当成城市
            if name == "苏州" and text[index : index + 3] == "苏州河":
                start = index + 2
                continue
            hits.append((index, name))
            break
    hits.sort()
    out: list[str] = []
    for _, name in hits:
        if name not in out:
            out.append(name)
    return out


def _parse_route(text: str, plan_city: str = "") -> tuple[str, str]:
    """作用：从一句话里解析出发城市和到达城市。
    输入：text 为用户原话；plan_city 为当前行程城市。
    输出：(出发城市, 到达城市)，没有识别到的为空串。
    """
    origin = ""
    dest = ""
    # 先去掉日期和查询口气，避免“29日上海到常州”被截成“日上海”
    cleaned = re.sub(
        r"(?:\d{4}[年./\-])?\d{1,2}[月./\-]\d{1,2}[日号]?|\d{1,2}月\d{1,2}[日号]?|"
        r"今天|明天|后天|昨天|大后天|这周末|下周末|周末|周[一二三四五六日天]|星期[一二三四五六日天]|"
        r"查一下|查查|帮我查|看看|看一下|有没有|我想知道|请问",
        " ",
        text or "",
    )
    match = ROUTE_RE.search(cleaned)
    if match:
        origin = _clean_city(match.group(1))
        dest = _clean_city(match.group(2))
    # “从X出发”“去Y”这类分开说的方向，优先按语义标记取，不能按城市出现顺序猜
    if not origin:
        origin_match = re.search(r"(?:从|由|自)\s*([\u4e00-\u9fff]{2,6}?)\s*(?:出发|发车|启程|走)", cleaned)
        if origin_match:
            origin = _clean_city(origin_match.group(1))
    if not dest:
        dest_match = re.search(r"(?:去|到|至|前往|飞往)\s*([\u4e00-\u9fff]{2,6}?)(?=的|，|,|。|！|？|\s|出发|从|由|车票|火车|高铁|动车|列车|车次|$)", cleaned)
        if dest_match:
            dest = _clean_city(dest_match.group(1))
    if not dest:
        found = TO_ONLY_RE.search(cleaned)
        if found:
            dest = _clean_city(found.group(1))
    if not origin:
        found = FROM_ONLY_RE.search(cleaned)
        if found:
            origin = _clean_city(found.group(1))
    found_cities = _cities_in_order(cleaned, plan_city)
    if not origin and found_cities:
        if not dest and len(found_cities) >= 2:
            origin, dest = found_cities[0], found_cities[1]
        elif dest and found_cities[0] != dest:
            origin = found_cities[0]
    return _normalize_place(origin), _normalize_place(dest)


def _fill_city_answer(text: str, pattern: str) -> str:
    """作用：从追问后的短回答里取出城市名。
    输入：text 为用户回答；pattern 为方向正则。
    输出：城市名或空串。
    """
    found = re.search(pattern, text or "")
    if found:
        city = _clean_city(found.group(1))
        if city:
            return city
    cleaned = re.sub(r"[\s，,。！？；;：:]+", "", text or "")
    if 2 <= len(cleaned) <= 6 and re.fullmatch(r"[\u4e00-\u9fff]+", cleaned):
        return _clean_city(cleaned)
    return ""


def _plan_default_date(plan: dict | None, today) -> str:
    """作用：没有说日期时，用当前行程里最近的未来日期。
    输入：plan 为行程计划；today 为今天。
    输出：ISO 日期或空串。
    """
    dates = [str(item) for item in ((plan or {}).get("dates") or []) if str(item)]
    if not dates:
        return ""
    future = [item for item in dates if item >= today.isoformat()]
    return future[0] if future else dates[0]


def train_candidate_id(item: dict, params: dict) -> str:
    """作用：为同一查询条件下的车次生成稳定候选 ID，供多轮选择和版本核验。
    输入：item 为车次条目；params 为查询条件。
    输出：稳定字符串 ID。
    """
    train_no = str(item.get("train_no") or "").strip() or "unknown"
    date = str((params or {}).get("departureDate") or "").strip()
    origin = str((params or {}).get("departureCityName") or "").strip()
    dest = str((params or {}).get("arrivalCityName") or "").strip()
    return f"train:{date}:{origin}:{dest}:{train_no}"


def _save_train_task(runtime, ctx, params: dict, result: dict) -> None:
    """作用：把火车查询条件、候选、展示顺序和有效期写入工作记忆。
    输入：runtime、ctx、params、result。
    输出：无。
    """
    if ctx is None:
        return
    try:
        status = str(result.get("status") or "")
        items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
        candidates = []
        for item in items[:6]:
            row = dict(item)
            row["candidate_id"] = train_candidate_id(row, params)
            candidates.append(row)
        order = [str(item.get("candidate_id")) for item in candidates]
        if ctx.pending_selection and ctx.pending_selection.get("task") == "train_search":
            ctx.clear_pending_action()
        task = {
            "query_id": f"q-{uuid.uuid4().hex[:12]}",
            "conditions": {"params": dict(params), "status": status, "warnings": list(result.get("warnings") or [])},
            "candidates": candidates,
            "display_order": order,
            "displayed_ids": order,
            "selected_ids": [],
            "cursor": len(order),
            "page_size": 6,
            "pending_ask": "",
            "observed_at": str(result.get("observed_at") or ""),
            "valid_until": str(result.get("valid_until") or ""),
        }
        ctx.save_task("train_search", task)
    except Exception:
        pass


def _format_result(result: dict) -> str:
    """作用：把网关返回的车次列表整理成对话可读文本。
    输入：result 为统一查询结果。
    输出：中文回执。
    """
    status = str(result.get("status") or "")
    from_city = str((result.get("query_scope") or {}).get("departureCityName") or "")
    to_city = str((result.get("query_scope") or {}).get("arrivalCityName") or "")
    date = str((result.get("query_scope") or {}).get("departureDate") or "")
    if status == "not_connected":
        return (
            "火车查询还没有连接途牛。请到「我的 → 服务连接」点火车票旁边的「连接」，"
            "完成途牛授权后再回来问我；不代订、不代扣。"
        )
    if status == "rate_limited":
        return "火车查询现在被限流了，请稍后再试；行程不会被改动。"
    if status == "timeout":
        return "火车查询超时了，没有拿到实时车次，请稍后再试。"
    if status == "empty":
        return f"没有查到 {date} {from_city} 到 {to_city} 的车次。可以换个日期、换个出发城市，或查询附近车站。"
    if status != "ok":
        return "这次火车查询暂时不可用，没有拿到实时车次；行程没有被改动，可以稍后再试。"
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    if not items:
        return f"没有查到 {date} {from_city} 到 {to_city} 的车次。"
    lines = [f"{date} {from_city} → {to_city} 查到的车次（只读，不代订）："]
    for index, item in enumerate(items[:6], start=1):
        train_no = str(item.get("train_no") or "车次未知")
        depart = str(item.get("from_station") or "")
        arrive = str(item.get("to_station") or "")
        dep_at = str(item.get("depart_at") or "")
        arr_at = str(item.get("arrive_at") or "")
        price_fen = item.get("lowest_price_fen")
        if isinstance(price_fen, int):
            price = f"最低约 {price_fen / 100:g} 元"
        else:
            price = "价格待核实"
        lines.append(f"{index}. {train_no}　{depart} {dep_at} → {arrive} {arr_at}　{price}")
    lines.append("列表里的最低价不是具体席别成交价，余票和席别需要点开车次详情核实。")
    return "\n".join(lines)


def _clear_train_pending(runtime, owner_id, pending_key, pending: dict) -> None:
    """作用：查询完成或取消后清掉火车追问状态。
    输入：runtime、owner_id、pending_key、pending 为当前待决字典。
    输出：无。
    """
    if "train" not in pending and "train_ask" not in pending:
        return
    after = dict(pending)
    after.pop("train", None)
    after.pop("train_ask", None)
    merge_pending(runtime, owner_id, pending_key, pending, after)


def _save_train_pending(runtime, owner_id, pending_key, pending: dict, train: dict, ask: str) -> None:
    """作用：保存火车查询缺失字段，等待用户下一句补充。
    输入：runtime、owner_id、pending_key、pending、train、ask。
    输出：无。
    """
    after = dict(pending)
    after["train"] = train
    after["train_ask"] = ask
    merge_pending(runtime, owner_id, pending_key, pending, after)


def handle_train_chat(runtime, owner_id, pending_key, spoken: str, key: str, plan: dict | None = None, ctx=None) -> dict:
    """作用：处理对话里的火车查询请求与缺失字段追问。
    输入：runtime、owner_id、pending_key（行程或线程编号）、spoken、key、plan 为当前计划、ctx 为统一上下文。
    输出：含 action、text、train 的结果字典；不是火车查询时为空字典。
    """
    from app.agents.companion.service import now_of
    from app.services.trips import TripError

    text = (spoken or "").strip()
    pending = read_pending(runtime, owner_id, pending_key) or {}
    saved = pending.get("train") if isinstance(pending.get("train"), dict) else None
    ask = str(pending.get("train_ask") or "")
    is_train = bool(TRAIN_RE.search(text))
    if not is_train and not ask:
        return {}
    from app.services.trip_drafts import looks_like_create

    if ask and looks_like_create(text) and not is_train:
        _clear_train_pending(runtime, owner_id, pending_key, pending)
        return {}
    if ask and re.fullmatch(r"(先不查了|不查了|取消|算了|不用了|先不用)[。！!，,~～\s]*", text or ""):
        _clear_train_pending(runtime, owner_id, pending_key, pending)
        return {"action": "chat", "text": "好，这次不查火车了，行程没有被改动。", "train": {}}

    today = now_of(runtime).date()
    plan_city = str((plan or {}).get("city") or "").strip()
    if not plan_city and ctx is not None:
        plan_city = str(getattr(ctx, "city", "") or "").strip()  # 草案阶段也能继承目的地，避免重复追问
    origin, dest = _parse_route(text, plan_city)
    # 草案/正式行程已有目的地时，默认把行程城市当成火车目的地（出发地由用户说）
    if plan_city and origin and not dest and origin != plan_city:
        dest = plan_city
    dates = _find_dates(text, today)
    date = dates[0] if dates else ""
    if ask and not origin and ask == "from":
        origin = _fill_city_answer(text, r"(?:从|由)?\s*([\u4e00-\u9fff]{2,6}?)\s*(?:出发|发车|走)")
    if ask and not dest and ask == "to":
        dest = _fill_city_answer(text, r"(?:去|到|至)\s*([\u4e00-\u9fff]{2,6}?)(?:$|[，,。\s]|的)")
    train = dict(saved or {})
    if origin:
        train["from"] = origin
    if dest:
        train["to"] = dest
    if date:
        train["date"] = date
    if not train.get("date"):
        fallback = _plan_default_date(plan, today) if not ask or ask == "date" else ""
        if fallback:
            train["date"] = fallback
    # 只在确实像火车查询时补问；上一轮正在追问时继续检查缺失
    if not train.get("from") or not train.get("to") or not train.get("date"):
        missing = "from" if not train.get("from") else "to" if not train.get("to") else "date"
        _save_train_pending(runtime, owner_id, pending_key, pending, train, missing)
        if missing == "from":
            prompt = f"从哪座城市出发去{train.get('to') or '目的地'}？告诉我就好，例如“从上海出发”。"
        elif missing == "to":
            prompt = f"从{train.get('from')}出发，要到哪座城市？"
        else:
            prompt = f"{train.get('from')}到{train.get('to')}哪一天出发？可以说“明天”或“12月29日”。"
        if saved or ask:
            prompt = "还差一点信息：" + prompt if ask != missing or saved else prompt
        return {"action": "train.ask", "text": prompt, "train": train}

    _clear_train_pending(runtime, owner_id, pending_key, pending)
    return execute_train_search(
        runtime,
        owner_id,
        ctx,
        key,
        origin=str(train["from"]),
        dest=str(train["to"]),
        date=str(train["date"]),
    )


def execute_train_search(runtime, owner_id, ctx, key: str, *, origin: str, dest: str, date: str) -> dict:
    """作用：结构化火车查询业务服务。规则入口与模型工具入口共用同一实现。
    输入：runtime、owner_id、ctx、key、origin、dest、date。
    输出：统一 train.query 结果，同时把候选写入工作记忆。
    """
    from app.services.trips import TripError

    params = {
        "departureCityName": str(origin),
        "arrivalCityName": str(dest),
        "departureDate": str(date),
    }
    try:
        from app.tools.gateway import lookup

        result = lookup(
            runtime,
            owner_id,
            {"operation": "train", "params": params},
            f"{key}-train-{uuid.uuid4().hex[:8]}",
        )
    except TripError as exc:
        message = "火车查询参数不完整或不可用，没有拿到车次；行程没有被改动。"
        if exc.code == "TOOL_BLOCKED":
            message = "火车查询当前被安全策略拦截，没有发起请求。"
        return {"action": "train.query", "text": message, "train": {"status": "error", **params}}
    _save_train_task(runtime, ctx, params, result)
    payload = {
        "status": str(result.get("status") or ""),
        "from": params["departureCityName"],
        "to": params["arrivalCityName"],
        "date": params["departureDate"],
        "items": result.get("items") or [],
        "warnings": result.get("warnings") or [],
    }
    return {"action": "train.query", "text": _format_result(result), "train": payload}
