"""本轮任务范围只根据已读回的行程、已保存焦点和既有意图判断。范围不明时返回空。"""
from __future__ import annotations

import re

from app.journal.intent import ASK_HELP, GENERATE_MARK, INCLUDE_MARK, parse_intent

CLOCK = re.compile(r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?!\d)")
CASUAL_TIME = re.compile(r"(只是说说|随口说说|只是聊聊|别改行程|不要改行程|先别改行程|昨晚.{0,12}(?:到|住|回)|刚到酒店|已经到酒店)")
OLD_ROUTES = {"decide", "chat", "recall", "correct", "omit", "undo_patch", "patch", "complete"}
LOOP_ACT = re.compile(
    r"(挪|改到|改成|推迟|延后|提前|取消|别去|换到|调整|调到|撤销|写进手账|收进手账|做本手账|做一本手账|生成手账|重新做|重新生成|"
    r"加入手账|放进手账|从手账|移出|撤回|标一下完成|完成奇遇|确认完成|"
    # R9 路线咨询与偏好记忆：这些请求必须在只读循环里走偏好检索和路线筛选，不能交给普通聊天模板
    r"帮我记住|记住|记一下|记下来|保存|忘掉|偏好|保留.{0,8}要求|"
    r"返程|够去哪儿|去哪儿逛|重新帮我选|参考依据|这一次最多|最多只想走|按这个来)"
)


def companion_loop_on() -> bool:
    import os

    return str(os.environ.get("TM_COMPANION_LOOP") or "") == "1"


def loop_request(spoken: str) -> bool:
    """作用：判断这句话是否真的在要求改行程或改手账，而不是普通聊天或要推荐。
    输入：spoken 为用户原话。
    输出：属于工具循环范围时为 True。
    """
    if old_path(spoken):  # 明确闲聊或旧路由不进入循环
        return False
    intent = parse_intent(spoken)
    if intent.route not in {"none", "chat"}:  # 规划、手账、决策等明确意图进入循环
        return True
    if intent.plan or intent.edit or intent.include or intent.generate or intent.recall or intent.correct:  # 结构化意图
        return True
    return bool(LOOP_ACT.search(spoken or ""))  # 带改期或手账动作词才进入循环


def old_path(spoken: str) -> bool:
    if CASUAL_TIME.search(spoken or ""):
        return True
    intent = parse_intent(spoken)
    if intent.route in OLD_ROUTES:
        return True
    if ASK_HELP.search(spoken):
        return True
    if intent.route == "join" and not intent.plan:
        return True
    if intent.route == "record":
        return True
    return False


def expected_tasks(spoken: str, focus: dict, activities: list[dict]) -> frozenset[str] | None:
    """能证明的子任务。不能证明时返回 None，循环继续。"""
    if old_path(spoken):
        return None
    intent = parse_intent(spoken)
    journal = bool(intent.include or intent.generate or INCLUDE_MARK.search(spoken) or GENERATE_MARK.search(spoken))
    named = [
        item
        for item in activities
        if not item.get("locked") and str(item.get("name") or "") and str(item.get("name")) in spoken
    ]
    clock = bool(CLOCK.search(spoken))
    plan = False
    if intent.plan or len(named) == 1:
        plan = True
    if focus.get("slot") == "time" and focus.get("stable") and (clock or not spoken.strip()):
        plan = True
    if focus.get("slot") == "time" and clock and not journal:
        plan = True
    tasks = set()
    if plan:
        tasks.add("plan")
    if journal:
        tasks.add("journal")
    if not tasks:
        return None
    if plan and len(named) > 1 and not focus.get("stable"):
        return None
    return frozenset(tasks)
