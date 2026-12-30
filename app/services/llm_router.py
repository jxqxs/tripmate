"""模型主导的混合工具路由：live 模式下由大模型选择工具并抽取参数，规则作为兜底。"""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime

from app.ai.gateway import execute
from app.services.trip_drafts import _find_dates

TOOLS = {
    "train_query",
    "hotel_query",
    "amap",
    "trip_create",
    "trip_summary",
    "trip_recommend",
    "trip_replan_nearby",
    "trip_confirm",
    "trip_cancel",
    "trip_edit",
    "session_action",
    "chat",
}

AMAP_OPS = {"weather", "poi", "nearby", "walking", "detail"}
CATEGORY_WORDS = {"景点", "美食", "餐厅", "公园", "博物馆", "咖啡", "咖啡店", "商场", "书店", "古镇", "寺庙", "景区"}

ROUTER_SYSTEM = """你是 TripMate 的对话路由器。根据用户这句话、当前时间和已知行程，决定调用哪个工具，并抽取参数。
只输出一个 JSON 对象，不要 Markdown 代码块，不要解释。格式：
{"tool":"工具名","args":{...},"reply":"给用户的自然回复（chat 或 trip_recommend 时填写，其余可为空字符串）"}

可选工具：
- train_query: 查火车/高铁/动车/车次/车票。args: from(出发城市), to(到达城市), date(YYYY-MM-DD，没说日期留空)
- hotel_query: 查酒店住宿。args: city, check_in(YYYY-MM-DD), check_out(YYYY-MM-DD), nights(数字)
- amap: 高德天气/地点/附近/步行/详情。args: op(weather|poi|nearby|walking|detail), city, keywords(地点或类别), origin, destination, date(YYYY-MM-DD), name(详情地点)
- trip_create: 用户要新建一趟行程或补充新行程信息。args: city, dates(YYYY-MM-DD数组), days(数字), party_size(数字), budget_yuan(数字), budget_unlimited(布尔), activities(景点名数组)
- trip_summary: 问当前行程/日期安排是什么。args 为空对象
- trip_recommend: 整趟行程规划/城市级多日路线推荐。用户没有给出自己当前所在的具体地点，或者想从城市范围重新安排整趟/多天行程时选它。args: interests(用户明确说出的兴趣偏好数组，没有就留空)；reply 可留空或给一句简短回应，系统会调用地图、天气和偏好算法生成按天日程
- trip_replan_nearby: 从用户当前位置出发重排附近路线。仅当用户明确说出自己当前所在的具体地点（如“我在常州博物馆”“我现在在红梅公园门口”“从青果巷出发”）并想安排接下来/今天/第N天的附近路线或换条路线时选它。args: origin(必填，当前所在的具体地点名，不要只填城市名), city(可选), day(可选：today/tomorrow/整数), interests(可选数组), radius_m(可选搜索半径米，默认3000)
- trip_confirm: 确认创建或确认行程改动。args 为空对象
- trip_cancel: 取消草案、放弃新建或取消改动。args 为空对象
- trip_edit: 已有行程里增加或删除地点。args: add(景点名数组), remove(景点名数组)
- session_action: 对已经查过的候选做选择、续推、看详情、改条件、确认或取消时选它。args: action(search|select|detail|more|refine|replace|cancel|confirm|reject), task(train_search|hotel_search|nearby_search，可留空表示当前任务), index(候选序号，可留空), name(候选名称，可留空), filters(可留空：sort=cheap/expensive, radius_m=数字, category=类别, center=中心地点, keyword=关键词)
- chat: 普通聊天、问时间、陈述经历、其他不调用工具的话。reply 填自然简洁的回复（2-3 句）

规则：
1. 用户问日期、星期、当前时间，按给定时间回答，不要编造。
2. 不要编造票价、车次、营业时间；不要答应代订、下单或支付。
3. 已有行程时，说“加上/去掉某个景点”用 trip_edit，不要用 trip_create。
4. 用户只是聊天或陈述经历时用 chat，reply 自然回应。
5. 区分整趟规划和附近重规划：用户明确给出当前位置的具体地点（“我在X/现在在X/从X出发”）并想安排接下来、今天或附近的路线时，选 trip_replan_nearby 并把该地点填进 origin；只说城市名（“我在常州”“去常州玩”）或要求整趟/多日行程时，选 trip_recommend。不要因为句子里有“路线”就一律选 trip_recommend。
6. 用户是在对上一轮候选做选择、续推、详情、改条件、确认或取消（如“第二个”“就这家”“刚才那个高铁”“还有吗”“换个便宜的”“还是第一家吧”）时选 session_action，只填动作和参数，不要自己编造候选编号或价格。
"""


def _clean_text(value, limit: int = 40) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    text = re.sub(r"[\r\n\t]+", " ", text)
    return text[:limit]


def _iso_date(value) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


def _iso_dates(value) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        parsed = _iso_date(item)
        if parsed and parsed not in out:
            out.append(parsed)
    return out[:15]


def _int_value(value, low: int, high: int) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if low <= number <= high else None


def _strings(value, limit: int = 8) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = _clean_text(item, 20)
        if text and text not in out:
            out.append(text)
    return out[:limit]


def parse_decision(blob: str) -> dict | None:
    """解析模型路由 JSON，校验工具名和参数类型。解析失败返回 None。"""
    text = (blob or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).strip().rstrip("`").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    tool = data.get("tool")
    if tool not in TOOLS:
        return None
    args = data.get("args") if isinstance(data.get("args"), dict) else {}
    reply = data.get("reply") if isinstance(data.get("reply"), str) else ""
    return {"tool": tool, "args": args, "reply": reply.strip()[:400]}


def build_utterance(decision: dict, today: date) -> str | None:
    """把路由结果拼成现有处理器能稳定识别的规范中文句子。"""
    tool = decision.get("tool")
    args = decision.get("args") or {}
    if tool == "chat":
        return None
    if tool == "train_query":
        origin = _clean_text(args.get("from") or args.get("origin") or "", 8)
        dest = _clean_text(args.get("to") or args.get("destination") or "", 8)
        day = _iso_date(args.get("date")) or (_find_dates(str(args.get("date") or ""), today)[0] if _find_dates(str(args.get("date") or ""), today) else "")
        if origin and dest:
            core = f"从{origin}到{dest}的火车票"
        elif origin:
            core = f"从{origin}出发的火车票"
        elif dest:
            core = f"去{dest}的火车票"
        else:
            core = "查火车票"
        return f"{core} {day}".strip()
    if tool == "hotel_query":
        city = _clean_text(args.get("city") or "", 8)
        check_in = _iso_date(args.get("check_in"))
        check_out = _iso_date(args.get("check_out"))
        nights = _int_value(args.get("nights"), 1, 30)
        head = f"查一下{city}的酒店" if city else "查酒店"
        parts = [head]
        if check_in:
            parts.append(f"{check_in}入住")
        if check_out:
            parts.append(f"{check_out}退房")
        elif nights:
            parts.append(f"住{nights}晚")
        return " ".join(parts)
    if tool == "amap":
        op = str(args.get("op") or "")
        city = _clean_text(args.get("city") or "", 8)
        keywords = _clean_text(args.get("keywords") or "", 20)
        if op == "weather":
            day = _iso_date(args.get("date"))
            return f"{city}天气 {day}".strip()
        if op == "poi":
            if keywords in CATEGORY_WORDS:
                return f"{city}有哪些{keywords}" if city else f"有哪些{keywords}"
            place = keywords or _clean_text(args.get("name") or "", 20)
            return f"{city}{place}在哪里" if place else f"{city}有哪些景点"
        if op == "nearby":
            return f"{city}附近{keywords or '景点'}"
        if op == "walking":
            origin = _clean_text(args.get("origin") or "", 20)
            dest = _clean_text(args.get("destination") or "", 20)
            return f"从{origin}步行到{dest}" if origin and dest else ""
        if op == "detail":
            name = _clean_text(args.get("name") or args.get("keywords") or "", 20)
            return f"{name}详情" if name else ""
        return ""
    if tool == "trip_create":
        city = _clean_text(args.get("city") or "", 8)
        dates = _iso_dates(args.get("dates"))
        days = _int_value(args.get("days"), 1, 30)
        party = _int_value(args.get("party_size"), 1, 20)
        budget = _int_value(args.get("budget_yuan"), 0, 10000000)
        unlimited = bool(args.get("budget_unlimited"))
        activities = _strings(args.get("activities"))
        parts = ["我想新建一趟行程"]
        if city:
            parts.append(f"目的地是{city}")
        def cn_day(iso: str) -> str:
            parsed = date.fromisoformat(iso)
            return f"{parsed.year}年{parsed.month}月{parsed.day}日"

        if dates:
            if days or len(dates) == 1:
                parts.append(f"{cn_day(dates[0])}出发")
            else:
                parts.append(f"{cn_day(dates[0])}到{cn_day(dates[-1])}")
        if days:
            parts.append(f"玩{days}天")
        elif dates and len(dates) > 1:
            parts.append(f"玩{len(dates)}天")
        if party:
            parts.append(f"{party}人")
        if budget is not None and not unlimited:
            parts.append(f"预算{budget}元")
        elif unlimited:
            parts.append("预算不限")
        if activities:
            parts.append("想去" + "、".join(activities))
        return "，".join(parts)
    if tool == "trip_summary":
        return "行程"
    if tool == "trip_recommend":
        interests = _strings(args.get("interests"), 3)
        if interests:
            return "推荐一些景点，我喜欢" + "和".join(interests)
        return "推荐一些景点"
    if tool == "trip_replan_nearby":
        origin = _clean_text(args.get("origin") or args.get("location") or args.get("from") or "", 24)
        if not origin:
            return None
        interests = _strings(args.get("interests"), 3)
        radius = _int_value(args.get("radius_m") or args.get("radius"), 300, 50000)
        day_value = args.get("day")
        day_text = ""
        if isinstance(day_value, int) and not isinstance(day_value, bool) and day_value > 0:
            day_text = f"第{day_value}天"
        else:
            raw_day = str(day_value or "").strip().lower()
            if raw_day in {"today", "今天", "今日", "now"}:
                day_text = "今天"
            elif raw_day in {"tomorrow", "明天", "明日"}:
                day_text = "明天"
            elif raw_day.isdigit() and int(raw_day) > 0:
                day_text = f"第{int(raw_day)}天"
        parts = [f"我在{origin}", "帮我换个路线"]
        if day_text:
            parts.append(day_text)
        if interests:
            parts.append("我喜欢" + "和".join(interests))
        if radius:
            parts.append(f"半径{radius}米内")
        return "，".join(parts)
    if tool == "trip_confirm":
        return "确认"
    if tool == "trip_cancel":
        return "取消"
    if tool == "trip_edit":
        add = _strings(args.get("add"))
        remove = _strings(args.get("remove"))
        pieces = []
        if add:
            pieces.append("加上" + "和".join(add))
        if remove:
            pieces.append("去掉" + "和".join(remove))
        return "，".join(pieces) if pieces else None
    return None


def _pending_summary(pending: dict) -> str:
    if not isinstance(pending, dict):
        return ""
    parts = []
    if isinstance(pending.get("train"), dict):
        train = pending["train"]
        parts.append(f"正在等火车查询补充字段：from={train.get('from') or ''} to={train.get('to') or ''} date={train.get('date') or ''}，当前追问{ pending.get('train_ask') or ''}")
    if isinstance(pending.get("hotel"), dict):
        hotel = pending["hotel"]
        parts.append(f"正在等酒店查询补充字段：city={hotel.get('city') or ''} check_in={hotel.get('check_in') or ''} check_out={hotel.get('check_out') or ''}，当前追问{pending.get('hotel_ask') or ''}")
    if isinstance(pending.get("amap"), dict):
        parts.append(f"正在等高德查询补充字段：op={pending['amap'].get('op') or ''}，当前追问{pending.get('amap_ask') or ''}")
    return "；".join(parts)


async def model_route(runtime, owner_id, spoken: str, moment: datetime, context: str, pending: dict, history: list[dict] | None = None) -> dict | None:
    """调用大模型选择工具并抽取参数。降级、解析失败或有风险时返回 None 交由规则兜底。"""
    from app.services.trip_drafts import time_context

    lines = [time_context(moment), f"用户这句话：{spoken}"]
    if context:
        lines.append("已知信息：" + context)
    pending_text = _pending_summary(pending)
    if pending_text:
        lines.append(pending_text)
    if history:
        lines.append("最近对话：")
        for item in history[-12:]:
            role = "用户" if item.get("role") == "user" else "搭子"
            lines.append(f"{role}：{str(item.get('text') or '')[:120]}")
    try:
        model = await execute(
            runtime,
            owner_id,
            {
                "task": "chat",
                "operation": "short",
                "operation_id": f"route-{uuid.uuid4().hex}",
                "text": spoken,
                "system": ROUTER_SYSTEM + "\n" + "\n".join(lines),
                "allowed_ids": [],
                "root_run_id": uuid.uuid4(),
                "max_tokens": 400,
            },
        )
    except Exception:
        return None
    if model.get("status") != "ok" or not model.get("output"):
        return None
    return parse_decision(str(model["output"].get("text") or ""))
