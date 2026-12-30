"""离线观察驱动的模拟决策。只用于隔离联调，不代表真实模型成绩。"""
from __future__ import annotations

import json
import re


def _call(n: int, name: str, args: dict | None = None) -> dict:
    return {
        "tool_calls": [
            {
                "id": f"sim_{n}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args or {}, ensure_ascii=False)},
            }
        ]
    }


def _user(messages: list[dict]) -> dict:
    for item in messages:
        if item.get("role") == "user":
            return json.loads(item.get("content") or "{}")
    return {}


def _tools(messages: list[dict]) -> list[dict]:
    rows = []
    for item in messages:
        if item.get("role") == "tool":
            rows.append(json.loads(item.get("content") or "{}"))
    return rows


def _clock(text: str) -> str:
    found = re.search(r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?!\d)", text)
    if not found:
        return ""
    hour, minute = found.group(0).split(":")
    return f"{int(hour):02d}:{minute}"


def _minutes_in(text: str) -> int | None:
    found = re.search(r"(?:最多|不超过|只走|多走|最多只想走|这一次最多|上限)\D{0,6}?(\d{1,4}|[零一二两三四五六七八九十]{1,3})\s*(?:分钟|分)", text)
    if not found:
        found = re.search(r"(\d{1,4}|[零一二两三四五六七八九十]{1,3})\s*(?:分钟|分)", text)
    if not found:
        return None
    token = found.group(1)
    if token.isdigit():
        return int(token)
    table = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if token == "十":
        return 10
    if "十" in token:
        left, right = token.split("十", 1)
        return (table.get(left, 1) if left else 1) * 10 + (table.get(right, 0) if right else 0)
    return table.get(token)


def _interest_in(text: str) -> str:
    found = re.search(r"(?:喜欢拍|喜欢看|喜欢逛|喜欢|兴趣是|爱拍)([^，。；！？\s]+)", text)
    if not found:
        return ""
    value = found.group(1)
    for stop in ("这条", "这个", "的"):
        if stop in value:
            value = value.split(stop, 1)[0]
    return value.strip()


def _route_start(text: str) -> str:
    colon = _clock(text)
    if colon:
        return colon
    found = re.search(r"(?<!\d)([01]?\d|2[0-3])\s*点(?:\s*([0-5]?\d)\s*分)?(?!钟)", text)
    if found:
        return f"{int(found.group(1)):02d}:{int(found.group(2) or 0):02d}"
    return ""


class ObservingModel:
    """根据上一跳工具回执选择下一步。不接收标准工具序列。"""

    def __init__(self) -> None:
        self.count = 0

    def __call__(self, *, messages, tools):
        self.count += 1
        user = _user(messages)
        text = str(user.get("text") or "")
        focus = user.get("focus") or {}
        seen = _tools(messages)
        plan = next((item for item in seen if "activities" in item), None)
        sources = next((item for item in seen if "sources" in item), None)
        last = seen[-1] if seen else {}
        wants_book = "手账" in text
        clock = _clock(text)

        # R9: preference writes and route consultation.
        forget = any(word in text for word in ("忘掉", "忘记", "删掉", "删除", "撤回", "移除")) and "偏好" in text
        save = any(word in text for word in ("记住", "记一下", "记下", "保存")) and not forget
        wants_route = any(word in text for word in ("返程", "够去哪儿", "推荐", "重新帮我选", "参考依据", "去哪儿", "按这个来", "这一次最多", "最多只想走"))
        pref_result = next((item for item in seen if "items" in item and "retrieval" in item), None)
        places_result = next((item for item in seen if "places" in item), None)
        route_result = next((item for item in seen if item.get("status") in {"ok", "no_fit", "need_route", "conflict", "ask"} and "choices" in item), None)
        if save:
            saved_keys = {
                (item.get("preference") or {}).get("key")
                for item in seen
                if item.get("code") == "OK" and isinstance(item.get("preference"), dict)
            }
            interest = _interest_in(text)
            if interest and "interest" not in saved_keys:
                return _call(self.count, "save_preference", {"key": "interest", "value": interest, "scope": "trip", "purpose": "route_recommendation"})
            minutes = _minutes_in(text)
            if minutes is not None and "walk_max_min" not in saved_keys:
                return _call(self.count, "save_preference", {"key": "walk_max_min", "value": str(minutes), "scope": "trip", "purpose": "route_recommendation"})
            return _call(self.count, "finish")
        if forget:
            already = any(item.get("code") in {"OK", "NOT_FOUND", "NOT_APPROVED"} and "remaining" in item for item in seen)
            if not already:
                target = "interest" if re.search(r"(喜欢|兴趣|拍|红砖|建筑)", text.split("忘掉", 1)[0] + text.split("忘掉", 1)[-1].split("保留", 1)[0]) else "walk_max_min"
                return _call(self.count, "forget_preference", {"key": target})
            return _call(self.count, "finish")
        if wants_route:
            if pref_result is None:
                return _call(self.count, "preferences")
            if places_result is None:
                return _call(self.count, "places")
            if route_result is None:
                override = _minutes_in(text) if re.search(r"(这一次|本轮|这次|只想走|最多只想走)", text) and not re.search(r"(喜欢|兴趣)", text.split("最多", 1)[0]) else None
                return _call(self.count, "recommend_stops", {"start": _route_start(text), "current_walk_max_min": override, "current_interest": None})
            return _call(self.count, "finish")
        planned = any(item.get("domain") == "plan" and item.get("code") == "PREVIEW" for item in seen)
        booked = any(item.get("domain") == "journal" for item in seen)
        if plan is None and (clock or focus or wants_book or "挪" in text or "改" in text):
            return _call(self.count, "itinerary")
        moved = any(item.get("code") in {"PREVIEW", "CONFLICT"} and item.get("domain") == "plan" for item in seen)
        if plan is not None and clock and not moved and last.get("code") not in {"PREVIEW", "CONFLICT", "MISSING_TIME", "NOT_APPROVED"}:
            target = str(focus.get("target") or "")
            if not target:
                named = [item for item in plan["activities"] if item.get("name") and item["name"] in text and not item.get("locked")]
                target = named[0]["id"] if len(named) == 1 else ""
            if not target and not focus:
                movable = [item for item in plan["activities"] if not item.get("locked")]
                target = movable[0]["id"] if len(movable) == 1 else ""
            if target:
                return _call(self.count, "preview_move", {"target": target, "start": clock})
            if last.get("code") != "ASK":
                return _call(self.count, "clarify", {"slot": "activity", "target": ""})
        if plan is not None and not clock and last.get("code") != "ASK":
            named = [item for item in plan["activities"] if item.get("name") and item["name"] in text and not item.get("locked")]
            if len(named) == 1:
                return _call(self.count, "clarify", {"slot": "time", "target": named[0]["id"]})
        if wants_book and sources is None:
            return _call(self.count, "sources")
        if wants_book and sources is not None and not booked:
            chosen = [
                item["id"]
                for item in sources["sources"]
                if (not item.get("allowed")) and item.get("label") and item["label"] in text
            ]
            return _call(self.count, "preview_book", {"include": chosen})
        return _call(self.count, "finish")


class SimulatedSend:
    """把观察驱动回调包装成网关响应。外发计数保持为 0。"""

    def __init__(self, model: ObservingModel | None = None) -> None:
        self.model = model or ObservingModel()
        self.calls = 0

    def __call__(self, *, messages, tools):
        self.calls += 1
        message = self.model(messages=messages, tools=tools)
        return {"choices": [{"finish_reason": "tool_calls", "message": message}], "usage": None}
