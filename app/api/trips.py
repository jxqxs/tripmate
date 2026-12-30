"""旅行读写。客户端不能指定归属。"""
import uuid

from pydantic import BaseModel
from fastapi import APIRouter, Request

from app.services.trip_drafts import confirm_draft, confirm_draft_with_selection, read_draft, save_draft
from app.services.trips import TripError, create_trip, list_trips, read_private, read_trip, require_csrf, session_from_cookie

router = APIRouter(prefix="/api/v1")


class TripDraft(BaseModel):
    title: str = ""
    marker: str = ""


class DraftConfirmBody(BaseModel):
    """确认草案时可带上聊天线程和勾选的推荐景点。"""
    thread_id: uuid.UUID | None = None
    selected_suggestions: list[str] | None = None


class PlanDraftBody(BaseModel):
    """手动新建行程草案。确认前不落正式计划。"""
    city: str = ""
    dates: list[str] = []
    party_size: int = 1
    budget_fen: int = 0
    days: int = 1
    title: str = ""
    activities: list[dict] = []


def _writer_trips(request: Request):
    """作用：写草案时核对登录和 CSRF。
    输入：request。
    输出：用户编号。
    """
    owner_id, csrf_hash = _owner(request)
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)
    return owner_id


def _owner(request: Request):
    """作用：从会话 Cookie 找回用户。
    输入：request 为当前请求。
    输出：用户编号和 CSRF 哈希。没有会话时抛出 401。
    """
    found = session_from_cookie(request.app.state.runtime.engine, request.cookies.get("tm_session"))
    if found is None:
        raise TripError(401, "UNAUTHENTICATED")
    return found


@router.post("/trips")
def post_trip(request: Request, body: TripDraft | None = None):
    """作用：创建一条空旅行。相同幂等键和相同正文返回同一编号。
    输入：request 须带 CSRF 和 Idempotency-Key；body 含标题和可选标记。
    输出：含 trip_id 的字典。
    """
    owner_id, csrf_hash = _owner(request)
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)
    key = request.headers.get("idempotency-key", "").strip()
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")
    draft = body or TripDraft()
    title = draft.title
    if len(title) > 80:
        raise TripError(422, "INVALID_INPUT")
    runtime = request.app.state.runtime
    trip_id = create_trip(
        runtime.engine,
        owner_id,
        runtime.environment,
        key,
        {"title": title},
        runtime.private_dir,
        runtime.session_secret,
        runtime.redis,
        draft.marker or title or "empty",
    )
    return {"trip_id": str(trip_id)}


@router.post("/trips/drafts")
def post_trip_draft(request: Request, body: PlanDraftBody):
    """作用：保存一份未确认的行程草案。聊天和手动创建共用。
    输入：request、body。
    输出：草案。
    """
    owner_id = _writer_trips(request)
    return save_draft(request.app.state.runtime, owner_id, body.model_dump())


@router.get("/trips/drafts/{draft_id}")
def get_trip_draft(draft_id: str, request: Request):
    """作用：读取自己的未确认草案。
    输入：draft_id、request。
    输出：草案。
    """
    owner_id, _csrf = _owner(request)
    return read_draft(request.app.state.runtime, owner_id, draft_id)


@router.post("/trips/drafts/{draft_id}/confirm")
def post_trip_draft_confirm(draft_id: str, request: Request, body: DraftConfirmBody | None = None):
    """作用：确认草案并创建真实旅行。重复确认回放同一编号。
    输入：draft_id、request、可选 body.thread_id。
    输出：trip_id 和计划。
    """
    owner_id = _writer_trips(request)
    key = request.headers.get("idempotency-key", "").strip()
    thread_id = str(body.thread_id) if body and body.thread_id else None
    selected = body.selected_suggestions if body and body.selected_suggestions is not None else None
    return confirm_draft_with_selection(
        request.app.state.runtime,
        owner_id,
        draft_id,
        key,
        thread_id=thread_id,
        selected_names=selected,
    )


@router.get("/trips")
def get_trips(request: Request):
    """作用：列出当前用户在当前环境的旅行。
    输入：request 为当前请求。
    输出：含 trips 的字典。
    """
    owner_id, _csrf = _owner(request)
    runtime = request.app.state.runtime
    return {"trips": list_trips(runtime.engine, owner_id, runtime.environment)}


@router.get("/trips/{trip_id}")
def get_trip(trip_id: uuid.UUID, request: Request):
    """作用：读取一条旅行。别人的旅行当作不存在。
    输入：trip_id 为旅行编号；request 为当前请求。
    输出：旅行字典。看不见时抛出 404。
    """
    owner_id, _csrf = _owner(request)
    runtime = request.app.state.runtime
    row = read_trip(runtime.engine, owner_id, runtime.environment, trip_id)
    if row is None:
        raise TripError(404, "NOT_FOUND")
    return row


@router.get("/trips/{trip_id}/events")
def get_events(trip_id: uuid.UUID, request: Request):
    """作用：读取一条旅行的到访事件。
    输入：trip_id 为旅行编号；request 为当前请求。
    输出：含 events 的字典。M07 之前为空列表。看不见时抛出 404。
    """
    owner_id, _csrf = _owner(request)
    runtime = request.app.state.runtime
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    if int(str(request.app.state.summary.stage)[1:]) < 7:
        return {"events": []}  # M07 之前还没有到访表
    from app.services.plans import list_events  # 延迟导入，避免 M01 启动时加载规划模块
    return {"events": list_events(runtime, owner_id, trip_id)}  # 只返回当前用户的到访


@router.get("/trips/{trip_id}/file")
def get_file(trip_id: uuid.UUID, request: Request):
    """作用：读取这条旅行的私有标记。
    输入：trip_id 为旅行编号；request 为当前请求。
    输出：含 marker 的字典。看不见时抛出 404。
    """
    owner_id, _csrf = _owner(request)
    runtime = request.app.state.runtime
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    text = read_private(runtime.private_dir, runtime.environment, owner_id, trip_id)
    if text is None:
        raise TripError(404, "NOT_FOUND")
    return {"marker": text}
