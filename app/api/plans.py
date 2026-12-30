"""行程计划、提案、确认、到访和实付入口。"""
import uuid  # 路径里的旅行和提案编号

from fastapi import APIRouter, Request  # 读取会话和请求头
from pydantic import BaseModel, Field  # 限制请求字段

from app.agents.planner.service import create_proposal, read_proposal, sample_plan  # 提案只由 Planner 生成
from app.services.itinerary_legs import build_itinerary_legs  # 右侧多日预览的相邻景点距离
from app.services.plans import add_event, add_expense, commit_decision, read_plan, save_initial_plan  # 只有计划服务能提交版本
from app.services.trips import TripError, read_trip, require_csrf, session_from_cookie  # 登录和 CSRF

router = APIRouter(prefix="/api/v1")  # 与其他接口共用前缀


class PlanDraft(BaseModel):
    """建立第 1 版计划。"""
    sample: str | None = None  # 填 qinghe 时使用验收样例
    plan: dict | None = None  # 也可直接提交结构化计划


class ProposalDraft(BaseModel):
    """生成一份变更提案。"""
    base_revision: int = Field(strict=True, ge=0)  # 当前正式版本
    goal: dict = Field(default_factory=dict)  # 取消、追加或改价目标


class DecisionDraft(BaseModel):
    """接受或拒绝提案。"""
    decision: str  # accept 或 reject
    base_revision: int = Field(strict=True, ge=0)  # 确认时的基础版本
    preview_ref: str  # 生成预览时发给客户端的摘要


class EventDraft(BaseModel):
    """一条到访事实。"""
    place_id: str  # 地点编号
    kind: str = "visited"  # 默认到访
    note: str = ""  # 备注
    occurred_at: str | None = None  # 发生时间，可空


class ExpenseDraft(BaseModel):
    """一笔实付或计划外消费。"""
    slot: int | None = None  # 对应费用行；为空表示计划外自由消费
    amount_fen: int = Field(ge=0)  # 实付分
    title: str = ""  # 消费项目，如 海南鸡饭
    category: str = "其他"  # 分类
    source: str = "user"  # 来源
    refund_status: str = "none"  # 退款状态


def _owner(request: Request):
    """作用：从会话找回登录用户。
    输入：request 为当前请求。
    输出：用户编号和 CSRF 哈希。
    """
    found = session_from_cookie(request.app.state.runtime.engine, request.cookies.get("tm_session"))  # 读 Cookie
    if found is None:
        raise TripError(401, "UNAUTHENTICATED")  # 未登录
    return found  # 用户和 CSRF


def _writer(request: Request) -> uuid.UUID:
    """作用：确认写操作已登录且 CSRF 正确。
    输入：request 为当前请求。
    输出：用户编号。
    """
    owner_id, csrf_hash = _owner(request)  # 先登录
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)  # 写操作核对 CSRF
    return owner_id  # 归属只来自会话


@router.post("/trips/{trip_id}/plan")
def post_plan(trip_id: uuid.UUID, request: Request, body: PlanDraft):
    """作用：写入第 1 版正式计划。
    输入：trip_id、request、body。
    输出：当前计划。
    """
    owner_id = _writer(request)  # 登录和 CSRF
    runtime = request.app.state.runtime  # 运行期
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")  # 旅行不存在
    plan = sample_plan() if body.sample == "qinghe" else body.plan  # 样例或用户计划
    if not isinstance(plan, dict) or not plan.get("activities"):
        raise TripError(422, "INVALID_INPUT")  # 没有活动不能建计划
    key = request.headers.get("idempotency-key", "").strip()  # 幂等键
    return save_initial_plan(runtime, owner_id, trip_id, key, plan)  # 写入第 1 版


@router.get("/trips/{trip_id}/plan")
def get_plan(trip_id: uuid.UUID, request: Request):
    """作用：读取当前正式计划。
    输入：trip_id 和 request。
    输出：计划。没有版本时 404。
    """
    owner_id, _csrf = _owner(request)  # 读取也要登录
    runtime = request.app.state.runtime  # 运行期
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")  # 旅行不存在
    plan = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)  # 当前版本
    if plan is None:
        raise TripError(404, "NOT_FOUND")  # 尚未建计划
    return plan  # 含 revision 和费用


@router.get("/trips/{trip_id}/legs")
def get_trip_legs(trip_id: uuid.UUID, request: Request):
    """作用：读取当前行程相邻景点的距离与通行耗时，供右侧多日行程预览展示。
    输入：trip_id 和 request。
    输出：{trip_id, revision, legs}。还没有计划时返回空列表。
    """
    owner_id, _csrf = _owner(request)
    runtime = request.app.state.runtime
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    plan = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    if plan is None:
        return {"trip_id": str(trip_id), "revision": 0, "legs": []}
    return build_itinerary_legs(runtime, owner_id, trip_id, plan)


@router.post("/trips/{trip_id}/proposals")
def post_proposal(trip_id: uuid.UUID, request: Request, body: ProposalDraft):
    """作用：生成变更提案，确认前不改正式计划。
    输入：trip_id、request、body。
    输出：差异和 preview_ref。
    """
    owner_id = _writer(request)  # 写操作
    key = request.headers.get("idempotency-key", "").strip()  # 幂等键
    return create_proposal(request.app.state.runtime, owner_id, trip_id, key, body.model_dump())  # 只写提案


@router.get("/proposals/{proposal_id}")
def get_proposal(proposal_id: uuid.UUID, request: Request):
    """作用：读取提案差异。
    输入：proposal_id 和 request。
    输出：提案。
    """
    owner_id, _csrf = _owner(request)  # 读取要登录
    return read_proposal(request.app.state.runtime, owner_id, proposal_id)  # 只看自己的


@router.post("/proposals/{proposal_id}/decisions")
def post_decision(proposal_id: uuid.UUID, request: Request, body: DecisionDraft):
    """作用：接受或拒绝提案。接受后才写入新版本。
    输入：proposal_id、request、body。If-Match 必须等于当前版本。
    输出：决定结果。
    """
    owner_id = _writer(request)  # 写操作
    key = request.headers.get("idempotency-key", "").strip()  # 幂等键
    from app.services.pending_cards import drop_pending_proposal

    try:
        result = commit_decision(
            request.app.state.runtime,
            owner_id,
            proposal_id,
            key,
            body.decision,
            body.base_revision,
            body.preview_ref,
            request.headers.get("if-match"),
        )  # 计划服务提交
    except TripError as exc:
        if exc.code in {"PRECONDITION", "VERSION_CONFLICT", "PROPOSAL_EXPIRED", "PREVIEW_MISMATCH", "PROPOSAL_CLOSED", "EVIDENCE_EXPIRED", "EVIDENCE_REFRESHED"}:
            trip = read_proposal(request.app.state.runtime, owner_id, proposal_id).get("trip_id")
            if trip:
                drop_pending_proposal(request.app.state.runtime, owner_id, uuid.UUID(str(trip)), str(proposal_id))
        raise
    drop_pending_proposal(request.app.state.runtime, owner_id, uuid.UUID(str(result["trip_id"])), str(proposal_id))
    return result


@router.post("/trips/{trip_id}/events")
def post_event(trip_id: uuid.UUID, request: Request, body: EventDraft):
    """作用：记录一条到访事实。
    输入：trip_id、request、body。
    输出：event_id。
    """
    owner_id = _writer(request)  # 写操作
    key = request.headers.get("idempotency-key", "").strip()  # 幂等键
    return add_event(request.app.state.runtime, owner_id, trip_id, key, body.model_dump())  # 计划确认不会自动到访


@router.get("/trips/{trip_id}/expenses")
def get_expenses(trip_id: uuid.UUID, request: Request):
    """作用：读取这趟旅行的记账明细和预算汇总。
    输入：trip_id 和 request。
    输出：{summary, items}；没有计划时也会返回已记录的消费。
    """
    from app.services.expenses import expense_summary

    owner_id, _csrf = _owner(request)
    runtime = request.app.state.runtime
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    summary = expense_summary(runtime, owner_id, trip_id)
    return {"trip_id": str(trip_id), "summary": summary, "items": summary.get("items") or []}


@router.post("/trips/{trip_id}/expenses")
def post_expense(trip_id: uuid.UUID, request: Request, body: ExpenseDraft):
    """作用：记录一笔实付。
    输入：trip_id、request、body。
    输出：expense_id。
    """
    owner_id = _writer(request)  # 写操作
    key = request.headers.get("idempotency-key", "").strip()  # 幂等键
    return add_expense(request.app.state.runtime, owner_id, trip_id, key, body.model_dump())  # 实付单独保存


@router.delete("/trips/{trip_id}/expenses/{expense_id}")
def remove_expense(trip_id: uuid.UUID, expense_id: str, request: Request):
    """作用：删除一笔记账记录。
    输入：trip_id、expense_id 和 request。
    输出：删除结果和最新汇总。
    """
    from app.services.expenses import delete_expense, expense_summary

    owner_id = _writer(request)
    runtime = request.app.state.runtime
    deleted = delete_expense(runtime, owner_id, trip_id, expense_id)
    summary = expense_summary(runtime, owner_id, trip_id)
    return {**deleted, "summary": summary}
