"""对话里的酒店查询：解析城市、入住和退房日期，通过工具网关调用途牛只读查询。"""
import re
import uuid
from datetime import date, timedelta

from app.services.pending_cards import merge_pending, read_pending
from app.services.train_chat import _cities_in_order, _clean_city, _fill_city_answer
from app.services.trip_drafts import _cn_number, _find_dates, _normalize_place

HOTEL_RE = re.compile(r"(酒店|住宿|住哪|住哪家|宾馆|民宿|客栈|旅馆|订房|房型|住一晚|住两晚|住几天)")
DETAIL_RE = re.compile(r"(详情|房型|房间|房价|价格明细|报价|第?[一二三四五六七八九十\d]+家)")
CANCEL_RE = re.compile(r"^(先不查了|不查了|取消|算了|不用了|先不用)[。！!，,~～\s]*$")
NIGHTS_RE = re.compile(r"住\s*([一二两三四五六七八九十\d]+)\s*(?:晚|夜)")
CHECKIN_WORD_RE = re.compile(r"(入住|住到|从|自)")
CHECKOUT_WORD_RE = re.compile(r"(退房|离店|住到|到)")


def _parse_nights(text: str) -> int | None:
    """作用：识别“住两晚”这类住宿晚数。
    输入：text 为用户原话。
    输出：晚数或空。
    """
    found = NIGHTS_RE.search(text or "")
    if not found:
        return None
    value = _cn_number(found.group(1))
    if value and 1 <= value <= 30:
        return int(value)
    return None


def _parse_city(text: str, plan_city: str = "", ask: str = "") -> str:
    """作用：解析酒店所在城市。
    输入：text 为用户原话；plan_city 为行程城市；ask 为当前追问字段。
    输出：城市名或空串。
    """
    match = re.search(
        r"(?:在|去|到|至|查一下|查查|看看|帮我查)\s*([\u4e00-\u9fff]{2,6}?)(?:的)?(?:酒店|住宿|宾馆|民宿|客栈|旅馆|住)",
        text or "",
    )
    if match:
        city = _clean_city(match.group(1))
        if city:
            return _normalize_place(city)
    from app.services.trip_drafts import _find_city

    dest = _find_city(text or "")  # 目的地优先，避免把“从扬州出发”的出发地当成酒店城市
    if dest:
        return _normalize_place(dest)
    found = _cities_in_order(text or "", plan_city)
    if found:
        return _normalize_place(found[0])
    if ask == "city":
        city = _fill_city_answer(text, r"([\u4e00-\u9fff]{2,6})")
        if city:
            return _normalize_place(city)
    if plan_city and not ask:
        return _normalize_place(plan_city)
    return ""


def _shift_iso(iso: str, days: int) -> str:
    """作用：把 ISO 日期前后平移若干天。
    输入：iso 为日期字符串；days 为天数。
    输出：新的 ISO 日期；解析失败时为空串。
    """
    try:
        base = date.fromisoformat(iso)
    except ValueError:
        return ""
    return (base + timedelta(days=days)).isoformat()


def _parse_dates(text: str, today, plan: dict | None) -> tuple[str, str]:
    """作用：解析入住和退房日期，必要时按晚数补退房日期。
    输入：text 为用户原话；today 为今天；plan 为当前计划。
    输出：(入住日期, 退房日期)，缺失的为空串。
    """
    dates = [item for item in _find_dates(text, today) if item]
    check_in = dates[0] if dates else ""
    check_out = dates[1] if len(dates) >= 2 else ""
    nights = _parse_nights(text)
    if check_in and not check_out and nights:
        check_out = _shift_iso(check_in, nights)
    if not check_in:
        plan_dates = [str(item) for item in ((plan or {}).get("dates") or []) if str(item)]
        future = [item for item in plan_dates if item >= today.isoformat()]
        if future:
            check_in = future[0]
            check_out = future[1] if len(future) >= 2 else _shift_iso(check_in, 1)
    if check_in and not check_out:
        check_out = _shift_iso(check_in, 1)
    return check_in, check_out


def _format_result(result: dict, detail: bool = False) -> str:
    """作用：把网关返回的酒店列表或房型整理成对话可读文本。
    输入：result 为统一查询结果；detail 表示详情结果。
    输出：中文回执。
    """
    status = str(result.get("status") or "")
    scope = result.get("query_scope") or {}
    city = str(scope.get("cityName") or "")
    check_in = str(scope.get("checkIn") or "")
    check_out = str(scope.get("checkOut") or "")
    span = f"{check_in} 入住，{check_out} 退房" if check_in and check_out else ""
    if status == "not_connected":
        return (
            "酒店查询还没有连接途牛。请到「我的 → 服务连接」点酒店旁边的「连接」，"
            "完成途牛授权后再回来问我；不代订、不代扣。"
        )
    if status == "rate_limited":
        return "酒店查询现在被限流了，请稍后再试；行程不会被改动。"
    if status == "timeout":
        return "酒店查询超时了，没有拿到实时房价，请稍后再试。"
    if status == "empty":
        return f"没有查到 {city} {span} 的可订酒店或房型。可以换个日期或换家酒店再试。"
    if status not in {"ok", "partial"}:
        return "这次酒店查询暂时不可用，没有拿到实时房价；行程没有被改动，可以稍后再试。"
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    if not items:
        return f"没有查到 {city} {span} 的酒店。"
    lines: list[str] = []
    if detail:
        lines.append(f"{city} {span} 的房型报价（只读，不代订）：")
        for item in items[:8]:
            name = str(item.get("name") or "酒店")
            room = str(item.get("room_name") or "房型待核实")
            rate = str(item.get("rate_name") or "")
            total_fen = item.get("total_fen")
            price = f"约 {total_fen / 100:g} 元" if isinstance(total_fen, int) else "价格待核实"
            stock = item.get("seat_stock")
            stock_text = "售罄" if item.get("sold_out") is True else f"余 {stock} 间" if isinstance(stock, int) else "库存待核实"
            lines.append(f"{name}　{room}　{rate}　{price}　{stock_text}".strip())
        lines.append("房型价格和库存以后续页面为准，这里不代订。")
    else:
        lines.append(f"{city} {span} 查到的酒店（只读，不代订）：")
        for index, item in enumerate(items[:6], start=1):
            name = str(item.get("name") or "酒店名待核实")
            price_fen = item.get("start_price_fen")
            price = f"起价约 {price_fen / 100:g} 元" if isinstance(price_fen, int) else "起价待核实"
            lines.append(f"{index}. {name}　{price}")
        lines.append("列表里是起价，不等于全程总价；想看某家酒店的房型和报价，可以说“看看第 1 家的详情”。")
    warnings = result.get("warnings") or []
    if "PRICE_SCOPE_UNKNOWN" in warnings:
        lines.append("有价格口径还没核实，先不要当作最终成交价。")
    return "\n".join(lines)


def _clear_hotel_pending(runtime, owner_id, pending_key, pending: dict) -> None:
    """作用：查询完成或取消后清掉酒店追问状态。
    输入：runtime、owner_id、pending_key、pending 为当前待决字典。
    输出：无。
    """
    if "hotel" not in pending and "hotel_ask" not in pending:
        return
    after = dict(pending)
    after.pop("hotel", None)
    after.pop("hotel_ask", None)
    merge_pending(runtime, owner_id, pending_key, pending, after)


def _save_hotel_pending(runtime, owner_id, pending_key, pending: dict, hotel: dict, ask: str) -> None:
    """作用：保存酒店查询缺失字段，等待用户下一句补充。
    输入：runtime、owner_id、pending_key、pending、hotel、ask。
    输出：无。
    """
    after = dict(pending)
    after["hotel"] = hotel
    after["hotel_ask"] = ask
    merge_pending(runtime, owner_id, pending_key, pending, after)


def _pick_hotel(text: str, options: list[dict], ask: str) -> tuple[str, str]:
    """作用：从用户原话里找到要查详情的酒店。
    输入：text 为用户原话；options 为上次酒店列表；ask 为当前追问字段。
    输出：(酒店编号, 酒店名称)。
    """
    for item in options or []:
        name = str(item.get("name") or "").strip()
        if name and name in (text or ""):
            return str(item.get("hotel_id") or ""), name
    order = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "首": 1}
    match = re.search(r"第?\s*([一二三四五六\d])\s*家?", text or "")
    if match:
        token = match.group(1)
        index = order.get(token) or (int(token) if token.isdigit() else 0)
        if 1 <= index <= len(options or []):
            picked = options[index - 1]
            return str(picked.get("hotel_id") or ""), str(picked.get("name") or "")
    if ask == "detail" and options:
        name = re.sub(r"(看看|查一下|详情|房型|酒店|的|吧|呢|[\s，,。！？])", "", text or "")
        if len(name) >= 2:
            return "", name
    return "", ""


def hotel_candidate_id(item: dict, params: dict) -> str:
    """作用：为酒店候选生成稳定 ID，跨轮选择和核验都使用它。
    输入：item 为酒店条目；params 为查询条件。
    输出：稳定字符串 ID。
    """
    hotel_key = str(item.get("hotel_id") or item.get("name") or "").strip()
    city = str((params or {}).get("cityName") or "").strip()
    check_in = str((params or {}).get("checkIn") or "").strip()
    check_out = str((params or {}).get("checkOut") or "").strip()
    return f"hotel:{city}:{check_in}:{check_out}:{hotel_key}"


def _save_hotel_task(runtime, ctx, params: dict, result: dict) -> None:
    """作用：把酒店查询条件、候选、展示顺序和价格有效期写入工作记忆。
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
            row["candidate_id"] = hotel_candidate_id(row, params)
            candidates.append(row)
        order = [str(item.get("candidate_id")) for item in candidates]
        if ctx.pending_selection and ctx.pending_selection.get("task") == "hotel_search":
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
        ctx.save_task("hotel_search", task)
    except Exception:
        pass


def handle_hotel_chat(runtime, owner_id, pending_key, spoken: str, key: str, plan: dict | None = None, ctx=None) -> dict:
    """作用：处理对话里的酒店查询请求、缺失字段追问和房型详情查询。
    输入：runtime、owner_id、pending_key（行程或线程编号）、spoken、key、plan 为当前计划、ctx 为统一上下文。
    输出：含 action、text、hotel 的结果字典；不是酒店查询时为空字典。
    """
    from app.agents.companion.service import now_of
    from app.services.trip_drafts import looks_like_create
    from app.services.trips import TripError

    text = (spoken or "").strip()
    pending = read_pending(runtime, owner_id, pending_key) or {}
    saved = pending.get("hotel") if isinstance(pending.get("hotel"), dict) else None
    ask = str(pending.get("hotel_ask") or "")
    is_hotel = bool(HOTEL_RE.search(text))
    if ask == "detail" and (isinstance(saved, dict) and saved.get("options")):
        is_hotel = is_hotel or bool(DETAIL_RE.search(text) or _pick_hotel(text, saved.get("options") or [], "detail")[1])
    elif DETAIL_RE.search(text) and isinstance(saved, dict) and saved.get("options"):
        is_hotel = is_hotel or bool(_pick_hotel(text, saved.get("options") or [], "detail")[1])
    if not is_hotel and not ask:
        return {}
    if ask and looks_like_create(text) and not is_hotel:
        _clear_hotel_pending(runtime, owner_id, pending_key, pending)
        return {}
    if ask and CANCEL_RE.fullmatch(text or ""):
        _clear_hotel_pending(runtime, owner_id, pending_key, pending)
        return {"action": "chat", "text": "好，这次不查酒店了，行程没有被改动。", "hotel": {}}

    today = now_of(runtime).date()
    plan_city = str((plan or {}).get("city") or "").strip()
    if not plan_city and ctx is not None:
        plan_city = str(getattr(ctx, "city", "") or "").strip()  # 草案阶段复用已说过的目的地
    hotel = dict(saved or {})
    options = [item for item in hotel.get("options") or [] if isinstance(item, dict)]
    detail_mode = bool(DETAIL_RE.search(text or "")) and bool(options)

    # 详情查询：沿用上次的城市和日期
    if detail_mode and hotel.get("hotel_id"):
        hotel_id = str(hotel.get("hotel_id") or "")
        hotel_name = str(hotel.get("hotel_name") or "")
    elif detail_mode:
        hotel_id, hotel_name = _pick_hotel(text, options, "detail")
        if not hotel_id and not hotel_name:
            return {"action": "hotel.ask", "text": "想看哪家酒店的详情？可以说“看看第 1 家”。", "hotel": hotel}
    else:
        hotel_id, hotel_name = "", ""

    city = _parse_city(text, plan_city, ask) if not detail_mode else str(hotel.get("city") or plan_city)
    check_in, check_out = ("", "")
    if detail_mode:
        check_in = str(hotel.get("check_in") or "")
        check_out = str(hotel.get("check_out") or "")
    else:
        check_in, check_out = _parse_dates(text, today, plan)
        if ask == "check_in" and not check_in and _find_dates(text, today):
            check_in = _find_dates(text, today)[0]
        if ask == "check_out":
            picked = _find_dates(text, today)
            if picked:
                check_out = picked[0]
            else:
                nights = _parse_nights(text)
                if nights and hotel.get("check_in"):
                    check_out = _shift_iso(str(hotel.get("check_in")), nights)
        if check_in and ask == "check_out" and not check_out:
            nights = _parse_nights(text)
            check_out = _shift_iso(check_in, nights) if nights else _shift_iso(check_in, 1)
        if not check_in:
            hotel_city = city or str(hotel.get("city") or "")
            check_in = str(hotel.get("check_in") or "")
            check_out = str(hotel.get("check_out") or "")

    if city:
        hotel["city"] = _normalize_place(city)
    if check_in:
        hotel["check_in"] = check_in
    if check_out:
        hotel["check_out"] = check_out
    if hotel_id:
        hotel["hotel_id"] = hotel_id
    if hotel_name:
        hotel["hotel_name"] = hotel_name

    if not detail_mode:
        missing = "city" if not hotel.get("city") else "check_in" if not hotel.get("check_in") else "check_out" if not hotel.get("check_out") else ""
        if missing:
            _save_hotel_pending(runtime, owner_id, pending_key, pending, hotel, missing)
            if missing == "city":
                prompt = "想查哪座城市的酒店？也可以直接说“查一下常州的酒店”。"
            elif missing == "check_in":
                prompt = f"{hotel.get('city')}哪一天入住、住几晚？可以说“12月29日入住，住两晚”。"
            else:
                prompt = f"{hotel.get('city')}住到哪一天退房？说一下退房日期，或者说“住两晚”。"
            if saved or ask:
                prompt = "还差一点信息：" + prompt
            return {"action": "hotel.ask", "text": prompt, "hotel": hotel}

    if not detail_mode:
        params = {
            "cityName": str(hotel["city"]),
            "checkIn": str(hotel["check_in"]),
            "checkOut": str(hotel["check_out"]),
        }
        if hotel.get("keyword"):
            params["keyword"] = str(hotel["keyword"])
    else:
        params = {
            "checkIn": str(hotel["check_in"]),
            "checkOut": str(hotel["check_out"]),
        }
        if hotel.get("hotel_id"):
            params["hotelId"] = str(hotel["hotel_id"])
        elif hotel.get("hotel_name"):
            params["hotelName"] = str(hotel["hotel_name"])
        else:
            _save_hotel_pending(runtime, owner_id, pending_key, pending, hotel, "detail")
            return {"action": "hotel.ask", "text": "想看哪家酒店的详情？可以说“看看第 1 家的详情”。", "hotel": hotel}

    if not detail_mode:
        outcome = execute_hotel_search(
            runtime,
            owner_id,
            ctx,
            key,
            city=str(hotel.get("city") or ""),
            check_in=str(hotel.get("check_in") or ""),
            check_out=str(hotel.get("check_out") or ""),
            keyword=str(hotel.get("keyword") or ""),
        )
        listed = [item for item in ((outcome.get("hotel") or {}).get("items") or []) if isinstance(item, dict)]
        hotel["options"] = listed[:6]
        hotel.pop("hotel_id", None)
        hotel.pop("hotel_name", None)
        _save_hotel_pending(runtime, owner_id, pending_key, pending, hotel, "")
        return outcome

    try:
        from app.tools.gateway import lookup

        result = lookup(
            runtime,
            owner_id,
            {"operation": "hotel", "params": params},
            f"{key}-hotel-{uuid.uuid4().hex[:8]}",
        )
    except TripError as exc:
        message = "酒店查询参数不完整或不可用，没有拿到酒店信息；行程没有被改动。"
        if exc.code == "TOOL_BLOCKED":
            message = "酒店查询当前被安全策略拦截，没有发起请求。"
        return {"action": "hotel.query", "text": message, "hotel": {"status": "error", **params}}

    status = str(result.get("status") or "")
    if detail_mode and hotel.get("city"):
        result = {**result, "query_scope": {**(result.get("query_scope") or {}), "cityName": str(hotel.get("city"))}}
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    if not detail_mode:
        hotel["options"] = items[:6]
        hotel.pop("hotel_id", None)
        hotel.pop("hotel_name", None)
        _save_hotel_pending(runtime, owner_id, pending_key, pending, hotel, "")
        _save_hotel_task(runtime, ctx, params, result)
    else:
        _clear_hotel_pending(runtime, owner_id, pending_key, pending)
    payload = {
        "status": status,
        "city": str(hotel.get("city") or ""),
        "checkIn": params.get("checkIn"),
        "checkOut": params.get("checkOut"),
        "detail": detail_mode,
        "items": items,
        "warnings": result.get("warnings") or [],
    }
    if detail_mode and hotel.get("hotel_id"):
        payload["hotelId"] = str(hotel.get("hotel_id"))
    return {
        "action": "hotel.detail" if detail_mode else "hotel.query",
        "text": _format_result(result, detail=detail_mode),
        "hotel": payload,
    }


def execute_hotel_search(runtime, owner_id, ctx, key: str, *, city: str, check_in: str, check_out: str, keyword: str = "") -> dict:
    """作用：结构化酒店查询业务服务。规则入口与模型工具入口共用同一实现。
    输入：runtime、owner_id、ctx、key、city、check_in、check_out、可选 keyword。
    输出：统一 hotel.query 结果，同时把候选写入工作记忆。
    """
    from app.services.trips import TripError

    params = {
        "cityName": str(city),
        "checkIn": str(check_in),
        "checkOut": str(check_out),
    }
    if keyword:
        params["keyword"] = str(keyword)
    try:
        from app.tools.gateway import lookup

        result = lookup(
            runtime,
            owner_id,
            {"operation": "hotel", "params": params},
            f"{key}-hotel-{uuid.uuid4().hex[:8]}",
        )
    except TripError as exc:
        message = "酒店查询参数不完整或不可用，没有拿到酒店信息；行程没有被改动。"
        if exc.code == "TOOL_BLOCKED":
            message = "酒店查询当前被安全策略拦截，没有发起请求。"
        return {"action": "hotel.query", "text": message, "hotel": {"status": "error", **params}}
    _save_hotel_task(runtime, ctx, params, result)
    items = [item for item in (result.get("items") or []) if isinstance(item, dict)]
    payload = {
        "status": str(result.get("status") or ""),
        "city": str(city),
        "checkIn": params.get("checkIn"),
        "checkOut": params.get("checkOut"),
        "detail": False,
        "items": items,
        "warnings": result.get("warnings") or [],
    }
    return {"action": "hotel.query", "text": _format_result(result, detail=False), "hotel": payload}
