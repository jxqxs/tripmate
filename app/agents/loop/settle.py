"""项目内提前返回。语义与 R8 参考实现一致，只接受服务器已核对的任务结果。"""
from dataclasses import dataclass  # 数据类基类
from enum import Enum  # 枚举基类


class Next(str, Enum):
    """作用：表示服务端核对后的循环去向。
    输入：无。
    输出：枚举值，供循环决定等待、返回或停止。
    """

    WAIT = "keep_normal_loop"  # 继续正常循环
    RETURN = "render_verified_results"  # 提前返回已核验结果
    STOP = "fail_closed"  # 条件不可信时安全停止


@dataclass(frozen=True)
class Outcome:
    """作用：记录一个子任务的服务器核对结果。
    输入：任务键、类型、准备状态、待用户确认状态与核对状态。
    输出：不可变的结果对象。
    """

    task: str  # 可信子任务键，不是列表位置
    kind: str  # ask 或 preview
    ready: bool  # 完整问题或卡片已构造完成
    pending_user: bool  # 已保存有效问题或卡片等待确认
    checked: bool  # 作用域、版本、槽位与绑定已核对


def decide(expected: frozenset[str] | None, receipts: tuple[Outcome, ...], *, context_valid: bool, protocol_error: bool = False) -> Next:
    """作用：根据服务器核对结果判断循环是否可以提前返回。
    输入：expected 为期望任务集合或 None，receipts 为结果元组，context_valid 与 protocol_error 为可信标记。
    输出：Next 枚举值；不修改入参。
    """
    if context_valid is not True or protocol_error is not False:  # 上下文不可信或协议错误时安全停止
        return Next.STOP
    if expected is not None and (type(expected) is not frozenset or any(type(key) is not str or not key.strip() for key in expected)):  # 期望任务集合类型不合法时停止
        return Next.STOP
    seen = set()  # 记录已核对的子任务键
    waiting = False  # 标记是否仍有未就绪的子任务
    for item in receipts:  # 逐个核对子任务结果
        if not isinstance(item, Outcome) or item.checked is not True:  # 结果类型错误或未核对时停止
            return Next.STOP
        if type(item.task) is not str or not item.task.strip() or item.task in seen:  # 任务键非法或重复时停止
            return Next.STOP
        if expected is not None and item.task not in expected:  # 出现范围外的子任务时停止
            return Next.STOP
        if item.kind not in ("ask", "preview") or item.pending_user is not True:  # 任务类型非法或未交给用户确认时停止
            return Next.STOP
        if item.ready is not True:  # 未就绪时继续等待
            waiting = True
        seen.add(item.task)  # 记录已核对的子任务
    if expected and seen == expected and not waiting:  # 所有期望任务均已就绪时返回
        return Next.RETURN
    return Next.WAIT  # 其他情况继续正常循环


__all__ = ["Next", "Outcome", "decide"]
