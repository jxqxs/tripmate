"""删除、清理回执、能力清单和混合意图。"""
import uuid  # 路径编号

from fastapi import APIRouter, Request  # 登录会话
from pydantic import BaseModel, Field  # JSON 体

from app.privacy.intents import disconnect, read_mixed, reject_plan, start_mixed  # 混合根任务
from app.privacy.service import capabilities, consents, delete_journal, delete_trip, read_request, run_cleanup  # 清理
from app.services.trips import TripError, require_csrf, session_from_cookie  # 登录和 CSRF

router = APIRouter(prefix="/api/v1")


class IntentDraft(BaseModel):
    """同时改行程和做手账。"""
    trip_id: str
    root_run_id: str | None = None
    plan: dict = Field(default_factory=dict)
    journal: dict = Field(default_factory=dict)


class RejectDraft(BaseModel):
    """拒绝混合意图里的提案。"""
    pass


def _owner(request: Request):
    """作用：从会话找回登录用户。
    输入：request。
    输出：用户编号和 CSRF 哈希。
    """
    found = session_from_cookie(request.app.state.runtime.engine, request.cookies.get("tm_session"))
    if found is None:
        raise TripError(401, "UNAUTHENTICATED")
    return found


def _writer(request: Request) -> uuid.UUID:
    """作用：写操作核对 CSRF。
    输入：request。
    输出：用户编号。
    """
    owner_id, csrf_hash = _owner(request)
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)
    return owner_id


@router.get("/capabilities")
def get_capabilities(request: Request):
    """作用：已核能力。
    输入：request。
    输出：模块列表。
    """
    _owner(request)
    return capabilities(request.app.state.runtime)


@router.get("/consents")
def get_consents(request: Request):
    """作用：当前授权，不含令牌。
    输入：request。
    输出：授权列表。
    """
    owner_id, _csrf = _owner(request)
    return consents(request.app.state.runtime, owner_id)


@router.delete("/trips/{trip_id}")
def remove_trip(trip_id: uuid.UUID, request: Request):
    """作用：删除旅行并写清理任务。
    输入：trip_id、request。
    输出：清理请求。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return delete_trip(request.app.state.runtime, owner_id, trip_id, key)


@router.delete("/journals/{journal_id}")
def remove_journal(journal_id: uuid.UUID, request: Request):
    """作用：独立删除手账。
    输入：journal_id、request。
    输出：清理请求。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return delete_journal(request.app.state.runtime, owner_id, journal_id, key)


@router.get("/privacy/requests/{request_id}")
def get_privacy(request_id: uuid.UUID, request: Request):
    """作用：清理进度。
    输入：request_id、request。
    输出：逐项回执。
    """
    owner_id, _csrf = _owner(request)
    return read_request(request.app.state.runtime, owner_id, request_id)


@router.post("/privacy/requests/{request_id}/run")
def post_privacy_run(request_id: uuid.UUID, request: Request):
    """作用：推进到期清理。重复执行安全。
    输入：request_id、request。
    输出：最新进度。
    """
    owner_id = _writer(request)
    return run_cleanup(request.app.state.runtime, owner_id, request_id)


@router.post("/intents", status_code=201)
def post_intent(request: Request, body: IntentDraft):
    """作用：并行改行程和做手账。
    输入：request、body。
    输出：两张卡和 root_run_id。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return start_mixed(request.app.state.runtime, owner_id, key, body.model_dump())


@router.get("/intents/{root_run_id}")
def get_intent(root_run_id: uuid.UUID, request: Request):
    """作用：恢复混合根任务。
    输入：root_run_id、request。
    输出：两张卡。
    """
    owner_id, _csrf = _owner(request)
    return read_mixed(request.app.state.runtime, owner_id, root_run_id)


@router.post("/intents/{root_run_id}/reject")
def post_intent_reject(root_run_id: uuid.UUID, request: Request):
    """作用：拒绝行程提案，手账保留。
    输入：root_run_id、request。
    输出：根任务。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return reject_plan(request.app.state.runtime, owner_id, root_run_id, key, request.headers.get("if-match"))


@router.post("/intents/{root_run_id}/disconnect")
def post_disconnect(root_run_id: uuid.UUID, request: Request):
    """作用：断开 SSE。卡片仍可恢复。
    输入：root_run_id、request。
    输出：根任务。
    """
    owner_id = _writer(request)
    return disconnect(request.app.state.runtime, owner_id, root_run_id)
