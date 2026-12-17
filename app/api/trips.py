"""旅行读写。客户端不能指定归属。"""
import uuid

from pydantic import BaseModel
from fastapi import APIRouter, Request

from app.services.trips import TripError, create_trip, list_trips, read_private, read_trip, require_csrf, session_from_cookie

router = APIRouter(prefix="/api/v1")


class TripDraft(BaseModel):
    title: str = ""
    marker: str = ""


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
    """作用：读取一条旅行的事件。当前还没有行程事件。
    输入：trip_id 为旅行编号；request 为当前请求。
    输出：含空 events 的字典。看不见时抛出 404。
    """
    owner_id, _csrf = _owner(request)
    runtime = request.app.state.runtime
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    return {"events": []}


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
