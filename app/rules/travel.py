"""行程时间窗和费用汇总。同一份规则给接口和后续 MCP 共用。"""
from typing import Annotated, Literal  # 限制秒、分和结果状态

from pydantic import BaseModel, ConfigDict, Field, model_validator  # 拒绝多余字段和悄悄转型


Seconds = Annotated[int, Field(strict=True, ge=0, le=604800)]  # 秒数必须是整数，最长一周
Fen = Annotated[int, Field(strict=True, ge=0, le=100_000_000)]  # 金额只收整数分


class Contract(BaseModel):
    """禁止隐含类型转换和额外字段。"""
    model_config = ConfigDict(extra="forbid", strict=True)  # 多字段或类型不对就拒绝


class WindowRequest(Contract):
    """一次到访窗口计算的输入。"""
    remaining_s: Seconds  # 距最晚到达还剩多少秒
    travel_s: Seconds | None  # 在途秒数。未知必须传空，不能写成 0
    activity_s: Annotated[int, Field(strict=True, gt=0, le=604800)]  # 活动本身需要的秒数
    buffer_s: Seconds = 900  # 默认预留 15 分钟


class WindowResult(Contract):
    """时间窗计算结果。"""
    status: Literal["fits", "conflict", "unknown"]  # 够用、冲突或路程未知
    available_s: int | None  # 扣掉路程和缓冲后的可用秒数
    slack_s: int | None  # 再扣活动后的余量，冲突时为负


class CostLine(Contract):
    """一项费用。"""
    slot: Annotated[int, Field(strict=True, ge=1, le=200)]  # 本次计算里的临时序号
    unit_fen: Fen | None  # 单价。未知时为空
    quantity: Annotated[int, Field(strict=True, ge=1, le=1000)]  # 数量
    actual_total_fen: Fen | None = None  # 已全额结算的实付。有值时替代估价


class BudgetRequest(Contract):
    """一次费用汇总的输入。"""
    budget_fen: Fen  # 预算上限，单位分
    items: list[CostLine] = Field(min_length=1, max_length=200)  # 至少一项

    @model_validator(mode="after")
    def unique_slots(self) -> "BudgetRequest":
        """作用：拒绝重复的费用序号。
        输入：无。读取当前各项 slot。
        输出：校验后的自身。重复时抛出 ValueError。
        """
        if len({row.slot for row in self.items}) != len(self.items):
            raise ValueError("duplicate_slot")  # 重号无法对账
        return self  # 序号唯一


class BudgetResult(Contract):
    """费用汇总结果。"""
    status: Literal["within", "exceeded", "unknown"]  # 未超、超支或仍有未知项
    known_fen: int  # 已知金额合计
    unknown_slots: list[int]  # 还不知道价格的序号
    remaining_fen: int | None  # 有未知项时余额为空，不能当成 0


def check_visit_window(request: WindowRequest) -> WindowResult:
    """作用：判断剩余时间能否放下路程、缓冲和活动。
    输入：request 含剩余秒数、路程、活动时长和缓冲。
    输出：是否放得下，以及可用时间和余量。
    """
    if request.travel_s is None:
        return WindowResult(status="unknown", available_s=None, slack_s=None)  # 路程未知就不能承诺赶得上
    free = request.remaining_s - request.travel_s - request.buffer_s  # 缓冲只在这里扣一次
    slack = free - request.activity_s  # 余量保留负号，便于解释冲突
    return WindowResult(
        status="fits" if slack >= 0 else "conflict",  # 余量为 0 仍算放得下
        available_s=max(0, free),  # 可用时间最小显示 0
        slack_s=slack,
    )


def summarize_trip_cost(request: BudgetRequest) -> BudgetResult:
    """作用：汇总已知费用。缺价时不把未知项当成 0。
    输入：request 含预算和各项费用。
    输出：已知合计、未知序号和余额。
    """
    total = 0  # 已知金额
    gaps = []  # 未知序号
    for row in request.items:
        if row.actual_total_fen is not None:
            total += row.actual_total_fen  # 全额实付替代估价，避免重复累加
        elif row.unit_fen is None:
            gaps.append(row.slot)  # 缺价只记账，不补 0
        else:
            total += row.unit_fen * row.quantity  # 单价乘数量
    balance = request.budget_fen - total  # 先按已知金额算差额
    return BudgetResult(
        status="exceeded" if balance < 0 else ("unknown" if gaps else "within"),  # 已知已超支时仍可判超支
        known_fen=total,
        unknown_slots=gaps,
        remaining_fen=None if gaps else balance,  # 有未知项时不给出可用余额
    )

def evaluate_return_window(
    *,
    start_at,
    activity_seconds: int | None,
    transfer_seconds: int | None,
    return_at,
    buffer_seconds: int | None,
) -> dict:
    """以带时区的完整日期时间按秒核对返程窗口。

    抵达 = 出发 + 游览 + 转场；剩余 = 返程 - 抵达；安全余量 = 剩余 - 预留缓冲。
    缺失时长或未带时区一律按无法核实处理，不按 0 分钟补齐，也不先取整到分钟。
    """
    from datetime import datetime, timedelta, timezone

    def aware(value) -> bool:
        return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None

    values = (activity_seconds, transfer_seconds, buffer_seconds)
    if not (aware(start_at) and aware(return_at)):
        return {"status": "unknown", "reason": "missing_timezone"}
    if return_at.tzinfo != start_at.tzinfo and return_at.utcoffset() != start_at.utcoffset():
        return {"status": "unknown", "reason": "timezone_mismatch"}
    if any(type(value) is not int or value < 0 for value in values) or activity_seconds <= 0:
        return {"status": "unknown", "reason": "missing_duration"}
    arrival_at = start_at + timedelta(seconds=activity_seconds) + timedelta(seconds=transfer_seconds)
    remaining_seconds = int((return_at - arrival_at).total_seconds())
    slack_seconds = remaining_seconds - buffer_seconds
    latest_start = return_at - timedelta(seconds=activity_seconds) - timedelta(seconds=transfer_seconds) - timedelta(seconds=buffer_seconds)
    if remaining_seconds < 0:
        status = "late"
    elif slack_seconds < 0:
        status = "buffer_short"
    else:
        status = "fits"
    return {
        "status": status,
        "arrival_at": arrival_at,
        "remaining_seconds": remaining_seconds,
        "buffer_seconds": buffer_seconds,
        "slack_seconds": slack_seconds,
        "latest_start": latest_start,
        "late_seconds": max(0, -remaining_seconds),
        "short_seconds": max(0, -slack_seconds),
    }
