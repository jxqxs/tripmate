"""同一份只读规则供本进程、MCP 适配器与离线测试共用。无 I/O，无模型。"""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

Seconds = Annotated[int, Field(strict=True, ge=0, le=604800)]
Fen = Annotated[int, Field(strict=True, ge=0, le=100_000_000)]


class Contract(BaseModel):
    """禁止隐含类型转换和额外字段，避免错误单位被静默接收。"""

    model_config = ConfigDict(extra="forbid", strict=True)


class WindowRequest(Contract):
    remaining_s: Seconds
    travel_s: Seconds | None
    activity_s: Annotated[int, Field(strict=True, gt=0, le=604800)]
    buffer_s: Seconds = 900


class WindowResult(Contract):
    status: Literal["fits", "conflict", "unknown"]
    available_s: int | None
    slack_s: int | None


def check_visit_window(request: WindowRequest) -> WindowResult:
    """检验一个已知窗口。剩余秒数由调用者按最新硬截止时间计算。

    travel_s 为完成这项活动需要的全部在途秒数，未知时不能用 0 顶替。
    可用时间最小显示为 0，余量保留负号供解释冲突。只表示时间是否够用。
    """
    if request.travel_s is None:
        return WindowResult(status="unknown", available_s=None, slack_s=None)
    free = request.remaining_s - request.travel_s - request.buffer_s
    slack = free - request.activity_s
    return WindowResult(
        status="fits" if slack >= 0 else "conflict",
        available_s=max(0, free),
        slack_s=slack,
    )


class CostLine(Contract):
    slot: Annotated[int, Field(strict=True, ge=1, le=200)]
    unit_fen: Fen | None
    quantity: Annotated[int, Field(strict=True, ge=1, le=1000)]
    actual_total_fen: Fen | None = None


class BudgetRequest(Contract):
    budget_fen: Fen
    items: list[CostLine] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_slots(self) -> "BudgetRequest":
        if len({row.slot for row in self.items}) != len(self.items):
            raise ValueError("duplicate_slot")
        return self


class BudgetResult(Contract):
    status: Literal["within", "exceeded", "unknown"]
    known_fen: int
    unknown_slots: list[int]
    remaining_fen: int | None


def summarize_trip_cost(request: BudgetRequest) -> BudgetResult:
    """计算已知金额。全额结算替代估价，含免费项目，部分付款需在上游拆分。

    有未知项时拒绝给出可用余额。已知总额已超预算时仍可明确判超支。
    """
    total = 0
    gaps = []
    for row in request.items:
        if row.actual_total_fen is not None:
            total += row.actual_total_fen
        elif row.unit_fen is None:
            gaps.append(row.slot)
        else:
            total += row.unit_fen * row.quantity
    balance = request.budget_fen - total
    return BudgetResult(
        status="exceeded" if balance < 0 else ("unknown" if gaps else "within"),
        known_fen=total,
        unknown_slots=gaps,
        remaining_fen=None if gaps else balance,
    )
