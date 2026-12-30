"""旅行记账服务：自然语言解析、自由消费记录、预算与计划/实际消费汇总。"""
from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import text

from app.services.plans import add_expense, read_plan
from app.services.trips import TripError, bind_user, read_trip

CATEGORIES = ("餐饮", "交通", "住宿", "门票", "购物", "娱乐", "其他")

_SUMMARY_RE = re.compile(
    r"(花了多少|花费多少|消费多少|支出多少|总共花|一共花|一共用了|总共用了|花销|开销|"
    r"还剩多少|剩余多少|预算还剩|预算还有|预算剩|还剩.*预算|"
    r"账单|消费明细|支出明细|记账记录|记账情况|我的消费|已消费|花了多少|剩多少钱)"
)
_CURRENCY_RE = re.compile(r"(?:￥|¥|RMB|rmb)?\s*(\d+(?:\.\d{1,2})?)\s*(?:元|块钱|块|圆)")
_SPEND_RE = re.compile(
    r"(?:花了|花掉|花|付了|付款|付|支付了|支付|消费了|消费|用掉了|用了)\s*(?:￥|¥|RMB|rmb)?\s*(\d+(?:\.\d{1,2})?)(?!\s*(?:天|小时|分钟|人|个|公里|千米|米|站|次))"
)
_TRAILING_RE = re.compile(r"(\d+(?:\.\d{1,2})?)\s*$")
_ADD_CUE_RE = re.compile(r"(花了|花掉|付了|付款|支付|消费|用了|用掉|记账|记一笔|记一下|记录一下|记下|记个|记一笔账)")
_ASK_RE = re.compile(r"(多少|几[个天元块]|吗|么\?|？|\?|是多少|要多少|多少钱)")
_JOURNAL_RE = re.compile(r"(加入|加进|写进|放进|加到).{0,8}手账|手账.{0,8}(删除|删掉|去掉|移除)")

_CATEGORY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("餐饮", re.compile(r"(饭|餐|吃|喝|咖啡|奶茶|火锅|面|粉|小吃|早餐|午餐|晚餐|夜宵|水果|零食|饮料|酒|鸡饭|烧烤|甜品|蛋糕)")),
    ("交通", re.compile(r"(打车|出租车|网约车|地铁|公交|火车|高铁|动车|机票|飞机|加油|停车|租车|过路费|车费|船票|大巴)")),
    ("住宿", re.compile(r"(酒店|住宿|民宿|旅馆|青旅|客栈|房费)")),
    ("门票", re.compile(r"(门票|景区|景点|博物馆|展览|游船票)")),
    ("购物", re.compile(r"(买|购物|纪念品|特产|礼物|超市|商场|衣服|鞋)")),
    ("娱乐", re.compile(r"(电影|ktv|演出|娱乐|游戏|按摩|演出票|体验)")),
]


def _guess_category(title: str) -> str:
    """作用：按消费项目关键词猜测分类。
    输入：消费项目名称。
    输出：标准分类。
    """
    value = str(title or "")
    for name, pattern in _CATEGORY_RULES:
        if pattern.search(value):
            return name
    return "其他"


def _clean_title(text: str) -> str:
    """作用：从记账原话里提取干净的项目名。
    输入：用户原话。
    输出：项目名称，取不到时为空。
    """
    value = str(text or "").strip()
    value = re.sub(r"^(?:请|麻烦)?(?:帮我|给我|我|把|将)\s*", "", value)
    value = re.sub(r"^(?:记一下|记一笔|记个|记录一下|记下|记账)\s*", "", value)
    value = re.sub(
        r"(?:花了|花掉|花|付了|付款|付|支付了|支付|消费了|消费|用掉了|用了)\s*(?:￥|¥|RMB|rmb)?\s*\d+(?:\.\d{1,2})?\s*(?:元|块钱|块|圆)?",
        " ",
        value,
    )
    value = re.sub(r"(?:￥|¥|RMB|rmb)?\s*\d+(?:\.\d{1,2})?\s*(?:元|块钱|块|圆)?", " ", value)
    value = value.strip(" ，,。.!！~：:")
    value = re.sub(r"^(?:今天|昨天|刚才|刚刚|中午|晚上|早上|在|去)\s*", "", value)
    value = re.sub(r"^(?:买了|买了一?|买|吃了|喝过|喝了|订了|订|用了)\s*", "", value)
    value = re.sub(r"^[份个杯碗张顿只瓶盒包串根件条]\s*", "", value)
    value = re.sub(r"[\s，,。.!！~：:]+", "", value)
    if len(value) > 30:
        value = value[:30]
    return value


def parse_expense_request(text: str) -> dict[str, Any] | None:
    """作用：解析用户原话是不是记一笔账或查询账单。
    输入：用户原话。
    输出：{action:"add", amount_fen, title, category} 或 {action:"summary"}；无关时为空。
    """
    value = str(text or "").strip()
    if not value or len(value) > 160:
        return None
    if _JOURNAL_RE.search(value):
        return None
    if _SUMMARY_RE.search(value) and not re.search(r"(记账|记一笔|帮我记)", value):
        return {"action": "summary"}
    if _SUMMARY_RE.search(value) and _ASK_RE.search(value):
        return {"action": "summary"}
    if not _ADD_CUE_RE.search(value):
        return None
    if _ASK_RE.search(value):
        return None
    amount_match = _SPEND_RE.search(value) or _CURRENCY_RE.search(value)
    if amount_match is None and re.search(r"(记账|记一笔|记一下|记录一下)", value):
        amount_match = _TRAILING_RE.search(value)
    if amount_match is None:
        return None
    try:
        amount_yuan = float(amount_match.group(1))
    except (TypeError, ValueError):
        return None
    amount_fen = int(round(amount_yuan * 100))
    if amount_fen <= 0:
        return None
    title = _clean_title(value)
    if not title:
        title = "一笔支出"
    category = _guess_category(value)
    return {"action": "add", "amount_fen": amount_fen, "title": title, "category": category, "text": value}


def _plan_cost_names(plan: dict | None) -> dict[int, str]:
    """作用：读取计划费用行编号到名称的映射。
    输入：计划字典。
    输出：{slot: name}。
    """
    out: dict[int, str] = {}
    for row in ((plan or {}).get("plan") or {}).get("costs") or []:
        try:
            slot = int(row.get("slot"))
        except (TypeError, ValueError):
            continue
        out[slot] = str(row.get("name") or "")
    return out


def list_expenses(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID) -> list[dict]:
    """作用：列出这趟旅行的全部记账记录。
    输入：runtime、owner_id、trip_id。
    输出：按时间排序的支出列表。
    """
    plan = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    cost_names = _plan_cost_names(plan)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                """
                SELECT id, slot, amount_fen, source, refund_status, title, category, created_at
                FROM app.trip_expenses
                WHERE environment = :environment AND trip_id = :trip_id
                ORDER BY created_at, id
                """
            ),
            {"environment": runtime.environment, "trip_id": trip_id},
        ).mappings().all()
    items = []
    for row in rows:
        slot = row["slot"]
        title = str(row["title"] or "").strip()
        if not title and slot is not None:
            title = cost_names.get(int(slot), "")
        if not title:
            title = "一笔支出"
        items.append(
            {
                "expense_id": str(row["id"]),
                "slot": slot,
                "title": title,
                "category": str(row["category"] or "其他") or "其他",
                "amount_fen": int(row["amount_fen"]),
                "source": str(row["source"] or "user"),
                "refund_status": str(row["refund_status"] or "none"),
                "created_at": row["created_at"].isoformat() if row["created_at"] else "",
                "active": str(row["refund_status"] or "none") != "refunded",
            }
        )
    return items


def expense_summary(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID) -> dict:
    """作用：汇总预算、计划消费和实际已消费金额。
    输入：runtime、owner_id、trip_id。
    输出：含 budget_fen、planned_fen、spent_fen、remaining_fen 和明细的字典。
    """
    plan = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    items = list_expenses(runtime, owner_id, trip_id)
    budget_fen = int((((plan or {}).get("plan") or {}).get("budget_fen")) or 0)
    planned_fen = int((plan or {}).get("known_fen") or 0)
    unknown_slots = list((plan or {}).get("unknown_slots") or [])
    spent_fen = sum(item["amount_fen"] for item in items if item["active"])
    unplanned_fen = sum(item["amount_fen"] for item in items if item["active"] and item["slot"] is None)
    slot_spent_fen = sum(item["amount_fen"] for item in items if item["active"] and item["slot"] is not None)
    refunded_fen = sum(item["amount_fen"] for item in items if not item["active"])
    remaining_fen = (budget_fen - spent_fen) if budget_fen > 0 else None
    plan_remaining_fen = int((plan or {}).get("remaining_fen")) if plan and (plan or {}).get("remaining_fen") is not None else None
    return {
        "trip_id": str(trip_id),
        "budget_fen": budget_fen,
        "planned_fen": planned_fen,
        "spent_fen": spent_fen,
        "unplanned_fen": unplanned_fen,
        "slot_spent_fen": slot_spent_fen,
        "refunded_fen": refunded_fen,
        "remaining_fen": remaining_fen,
        "plan_remaining_fen": plan_remaining_fen,
        "unknown_slots": unknown_slots,
        "items": items,
    }


def delete_expense(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, expense_id: str) -> dict:
    """作用：删除一笔属于自己的记账记录。
    输入：runtime、owner_id、trip_id、expense_id。
    输出：{deleted, expense_id}。
    """
    try:
        target = uuid.UUID(str(expense_id))
    except (TypeError, ValueError):
        raise TripError(422, "INVALID_INPUT")
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text(
                """
                SELECT id FROM app.trip_expenses
                WHERE environment = :environment AND trip_id = :trip_id AND id = :id
                """
            ),
            {"environment": runtime.environment, "trip_id": trip_id, "id": target},
        ).first()
        if row is None:
            raise TripError(404, "NOT_FOUND")
        conn.execute(
            text("DELETE FROM app.trip_expenses WHERE environment = :environment AND trip_id = :trip_id AND id = :id"),
            {"environment": runtime.environment, "trip_id": trip_id, "id": target},
        )
    return {"deleted": True, "expense_id": str(target)}


def _yuan(fen: int | None) -> str:
    """作用：把分格式化成元文本。
    输入：金额分。
    输出：如 20 或 20.5。
    """
    if fen is None:
        return "不限"
    value = int(fen) / 100
    return f"{value:.2f}".rstrip("0").rstrip(".")


def summary_text(summary: dict) -> str:
    """作用：把账单汇总写成用户可读的一句话。
    输入：expense_summary 返回字典。
    输出：中文摘要。
    """
    budget = int(summary.get("budget_fen") or 0)
    planned = int(summary.get("planned_fen") or 0)
    spent = int(summary.get("spent_fen") or 0)
    parts = []
    if budget > 0:
        parts.append(f"预算 {_yuan(budget)} 元")
    parts.append(f"计划消费 {_yuan(planned)} 元" if planned else "还没有计划消费")
    parts.append(f"已消费 {_yuan(spent)} 元")
    if budget > 0:
        remaining = int(summary.get("remaining_fen") or 0)
        parts.append(f"预算剩余 {_yuan(remaining)} 元")
    out = "，".join(parts) + "。"
    items = summary.get("items") or []
    if items:
        recent = "；".join(
            f"{item['title']} {_yuan(item['amount_fen'])} 元"
            for item in items[-5:]
            if item.get("active")
        )
        if recent:
            out += f"最近消费：{recent}。"
    return out


def add_expense_from_chat(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, key: str, spoken: str, parsed: dict | None = None) -> dict:
    """作用：对话记一笔账并返回最新汇总。
    输入：runtime、owner_id、trip_id、幂等键、用户原话、可选解析结果。
    输出：{expense, summary}。
    """
    parsed = parsed if isinstance(parsed, dict) and parsed.get("amount_fen") is not None else parse_expense_request(spoken)
    if not parsed or parsed.get("action") != "add":
        raise TripError(422, "AMOUNT_MISSING")
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    amount_fen = int(parsed.get("amount_fen") or 0)
    if amount_fen <= 0:
        raise TripError(422, "AMOUNT_MISSING")
    title = str(parsed.get("title") or "").strip()[:80] or "一笔支出"
    category = str(parsed.get("category") or "").strip()[:20] or _guess_category(title)
    if category not in CATEGORIES:
        category = _guess_category(title)
    saved = add_expense(
        runtime,
        owner_id,
        trip_id,
        key,
        {
            "amount_fen": amount_fen,
            "title": title,
            "category": category,
            "source": "chat",
            "refund_status": "none",
        },
    )
    summary = expense_summary(runtime, owner_id, trip_id)
    return {"expense": saved, "summary": summary}
