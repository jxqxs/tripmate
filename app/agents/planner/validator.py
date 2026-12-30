"""行程硬约束校验。只读计划和证据，不写版本。"""
from app.rules.travel import BudgetRequest, CostLine, WindowRequest, check_visit_window, summarize_trip_cost  # 复用 M06 纯函数
from app.services.plan_time import same_day_inverted


def _cost_lines(plan: dict, paid: dict[int, dict] | None = None) -> list[CostLine]:
    """作用：把计划费用行收成预算计算输入。
    输入：plan 为计划；paid 为按 slot 记录的实付。
    输出：CostLine 列表。
    """
    paid = paid or {}  # 没有实付就按估价
    lines = []  # 计算结果
    for row in plan.get("costs") or []:
        slot = int(row["slot"])  # 费用序号
        actual = None  # 默认没有实付
        expense = paid.get(slot)  # 这一项的实付
        if expense is not None and expense.get("refund_status") != "refunded":
            actual = int(expense["amount_fen"])  # 已付且未退款时用实付替代估价
        unit = row.get("unit_fen")  # 单价，可空
        lines.append(
            CostLine(
                slot=slot,
                unit_fen=None if unit is None else int(unit),
                quantity=int(row.get("quantity") or 1),
                actual_total_fen=actual,
            )
        )  # 未知单价保持空
    return lines  # 交给汇总函数


def summarize_plan(plan: dict, paid: dict[int, dict] | None = None) -> dict:
    """作用：汇总当前计划的已知费用和余额。
    输入：plan 为计划；paid 为实付。
    输出：含 status、known_fen、unknown_slots、remaining_fen 的字典。
    """
    lines = _cost_lines(plan, paid)  # 费用行
    if not lines:
        return {"status": "unknown", "known_fen": 0, "unknown_slots": [], "remaining_fen": None}  # 没有费用行就不能判断
    result = summarize_trip_cost(BudgetRequest(budget_fen=int(plan["budget_fen"]), items=lines))  # 整数分汇总
    return result.model_dump()  # 转成普通字典


def _activity_map(plan: dict) -> dict[str, dict]:
    """作用：按活动编号索引。
    输入：plan 为计划。
    输出：编号到活动的字典。
    """
    return {str(item["id"]): item for item in plan.get("activities") or []}  # 后写覆盖前写，样例里编号唯一


def validate_plan(base: dict, candidate: dict, paid: dict[int, dict] | None = None, evidence: dict | None = None) -> dict:
    """作用：校验候选计划是否可提交。
    输入：base 为当前正式计划；candidate 为提案计划；paid 为实付；evidence 为路程和消费许可。
    输出：feasible、incomplete 或 conflict，以及原因码。
    """
    evidence = evidence or {}  # 没有额外证据就只看计划本身
    reasons = []  # 原因码
    base_acts = _activity_map(base)  # 旧活动
    next_acts = _activity_map(candidate)  # 新活动
    for act_id, old in base_acts.items():
        keep = old.get("status") == "visited" or old.get("locked") or old.get("reservation")  # 到访、锁定、预约必须保留
        if keep and act_id not in next_acts:
            reasons.append("LOCKED_REMOVED")  # 不能删掉固定项
        if keep and act_id in next_acts:
            new = next_acts[act_id]  # 对照新计划
            if new.get("start") != old.get("start") or new.get("day") != old.get("day"):
                reasons.append("LOCKED_MOVED")  # 锁定项不能改时间
    for item in candidate.get("activities") or []:
        if item.get("status") == "cancelled":
            continue
        if same_day_inverted(item):
            reasons.append("NEGATIVE_INTERVAL")
    if candidate.get("conflict") == "LOCKED_OVERLAP":
        reasons.append("LOCKED_OVERLAP")
    extra = int(candidate.get("approved_extra_fen") or 0)  # 用户已同意的额外消费
    requested_extra = int(evidence.get("extra_cost_fen") or 0)  # 候选要求的额外消费
    if requested_extra > extra:
        reasons.append("UNAPPROVED_COST")  # 未同意消费直接拒绝
    travel_s = evidence.get("return_travel_s")  # 回站路程，可空
    activity_s = evidence.get("last_activity_s")  # 最后一站活动时长
    remaining_s = evidence.get("remaining_to_return_s")  # 距最晚到站剩余秒数
    if remaining_s is not None and activity_s is not None:
        window = check_visit_window(
            WindowRequest(
                remaining_s=int(remaining_s),
                travel_s=None if travel_s is None else int(travel_s),
                activity_s=int(activity_s),
                buffer_s=int(evidence.get("buffer_s") or 900),
            )
        )  # 复用到访窗口
        if window.status == "conflict":
            reasons.append("RETURN_CONFLICT")  # 赶不回锁定返程
        if window.status == "unknown":
            reasons.append("TRAVEL_UNKNOWN")  # 路程未知不能承诺可执行
    money = summarize_plan(candidate, paid)  # 费用
    if money["status"] == "exceeded":
        reasons.append("BUDGET_EXCEEDED")  # 已知金额已超预算
    if reasons:
        hard = [code for code in reasons if code != "TRAVEL_UNKNOWN"]  # 未知路程单独标 incomplete
        if hard:
            return {"status": "conflict", "reasons": reasons, "money": money}  # 硬冲突
        return {"status": "incomplete", "reasons": reasons, "money": money}  # 只能留草稿
    if money["unknown_slots"]:
        return {"status": "incomplete", "reasons": ["PRICE_UNKNOWN"], "money": money}  # 缺价待核
    return {"status": "feasible", "reasons": [], "money": money}  # 可以进入确认
