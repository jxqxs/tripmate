"""照片上传、分组、看图许可、独立事件和手账候选。"""
import json  # 表单里的拍摄时间列表
import uuid  # 路径编号
from datetime import datetime  # 解析拍摄时间

from fastapi import APIRouter, File, Form, Request, UploadFile  # 登录会话和上传
from fastapi.responses import Response  # 原件和预览不走公开 URL
from pydantic import BaseModel, Field  # JSON 体

from app.agents.companion.reminders import set_scope_consent  # 看图和定位
from app.media.service import (
    confirm_caption,
    confirm_event,
    create_event,
    delete_media,
    journal_candidates,
    list_events,
    list_visits,
    original_path,
    preview_bytes,
    private_index,
    purge_previews,
    queue_analyze,
    run_analyze,
    upload_batch,
)
from app.services.trips import TripError, require_csrf, session_from_cookie  # 登录和 CSRF

router = APIRouter(prefix="/api/v1")


class MediaConsentDraft(BaseModel):
    """图片相关授权。与主动提醒分开。"""
    cloud_image: bool | None = None
    location: bool | None = None
    private_index: bool | None = None


class AnalyzeDraft(BaseModel):
    """排队看图。"""
    media_ids: list[str] = Field(default_factory=list)


class EventDraft(BaseModel):
    """独立事件。trip_id 可空。"""
    media_id: str | None = None
    place_text: str = ""
    occurred_at: datetime | None = None
    timezone_known: bool = False
    confirmed: bool = False
    trip_id: str | None = None


class ConfirmEventDraft(BaseModel):
    """确认到访地点。"""
    place_text: str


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


@router.patch("/media/consents")
def patch_media_consents(request: Request, body: MediaConsentDraft):
    """作用：打开或关闭看图、定位或个人索引。
    输入：request、body。
    输出：已更新的授权列表。
    """
    owner_id = _writer(request)
    runtime = request.app.state.runtime
    updates = []
    for scope in ("cloud_image", "location", "private_index"):
        value = getattr(body, scope)
        if value is not None:
            updates.append(set_scope_consent(runtime.engine, owner_id, runtime.environment, scope, value))
    if not updates:
        raise TripError(422, "INVALID_INPUT")
    return {"items": updates}


@router.get("/media/private-index")
def get_private_index(request: Request):
    """作用：个人向量索引中的已确认说明。
    输入：request。
    输出：条目。
    """
    owner_id, _csrf = _owner(request)
    return private_index(request.app.state.runtime, owner_id)


@router.post("/media")
async def post_media(
    request: Request,
    files: list[UploadFile] = File(default_factory=list),
    captured_at: str | None = Form(default=None),
    trip_id: str | None = Form(default=None),
):
    """作用：上传一批图片并分组。
    输入：multipart 文件和可选拍摄时间 JSON。
    输出：素材和组。
    """
    owner_id = _writer(request)
    times = json.loads(captured_at) if captured_at else []
    incoming = []
    for index, upload in enumerate(files):
        data = await upload.read()
        stamp = None
        if index < len(times) and times[index]:
            stamp = datetime.fromisoformat(times[index])
        incoming.append({"filename": upload.filename, "mime": upload.content_type, "data": data, "captured_at": stamp})
    return upload_batch(request.app.state.runtime, owner_id, incoming, trip_id)


@router.get("/media/{media_id}")
def get_original(media_id: uuid.UUID, request: Request):
    """作用：私有读取原件。
    输入：media_id、request。
    输出：原件字节。
    """
    owner_id, _csrf = _owner(request)
    path = original_path(request.app.state.runtime, owner_id, media_id)
    return Response(path.read_bytes(), media_type="application/octet-stream")


@router.get("/media/{media_id}/preview")
def get_preview(media_id: uuid.UUID, request: Request):
    """作用：读取去定位预览。
    输入：media_id、request。
    输出：JPEG 字节。
    """
    owner_id, _csrf = _owner(request)
    data = preview_bytes(request.app.state.runtime, owner_id, media_id)
    return Response(data, media_type="image/jpeg")


@router.delete("/media/{media_id}")
def remove_media(media_id: uuid.UUID, request: Request):
    """作用：删除素材和原件。
    输入：media_id、request。
    输出：删除状态。
    """
    owner_id = _writer(request)
    return delete_media(request.app.state.runtime, owner_id, media_id)


@router.post("/media/purge-previews")
def post_purge(request: Request):
    """作用：清理过期预览。
    输入：request。
    输出：清理数量。
    """
    owner_id = _writer(request)
    return purge_previews(request.app.state.runtime, owner_id)


@router.post("/media/analyze")
def post_analyze(request: Request, body: AnalyzeDraft):
    """作用：排队看图，此时不发送。
    输入：request、body。
    输出：作业。
    """
    owner_id = _writer(request)
    return queue_analyze(request.app.state.runtime, owner_id, body.media_ids)


@router.post("/media/analyze/{job_id}/run")
async def post_analyze_run(job_id: uuid.UUID, request: Request):
    """作用：发送前再核对授权。
    输入：job_id、request。
    输出：作业结果。
    """
    owner_id = _writer(request)
    return await run_analyze(request.app.state.runtime, owner_id, job_id)


@router.post("/media/captions/{caption_id}/confirm")
def post_caption_confirm(caption_id: uuid.UUID, request: Request):
    """作用：确认说明。
    输入：caption_id、request。
    输出：说明。
    """
    owner_id = _writer(request)
    return confirm_caption(request.app.state.runtime, owner_id, caption_id)


@router.get("/journal-candidates")
def get_journal_candidates(request: Request):
    """作用：手账可用照片和已授权短评。
    输入：request。
    输出：候选。
    """
    owner_id, _csrf = _owner(request)
    return journal_candidates(request.app.state.runtime, owner_id)


@router.post("/events")
def post_event(request: Request, body: EventDraft):
    """作用：建立候选事件。默认未确认。
    输入：request、body。
    输出：事件。
    """
    owner_id = _writer(request)
    return create_event(request.app.state.runtime, owner_id, body.model_dump())


@router.post("/events/{event_id}/confirm")
def post_event_confirm(event_id: uuid.UUID, request: Request, body: ConfirmEventDraft):
    """作用：确认到访。
    输入：event_id、request、body。
    输出：事件。
    """
    owner_id = _writer(request)
    return confirm_event(request.app.state.runtime, owner_id, event_id, body.place_text)


@router.get("/events")
def get_events(request: Request, confirmed: bool | None = None):
    """作用：列出事件。
    输入：request、confirmed。
    输出：列表。
    """
    owner_id, _csrf = _owner(request)
    return list_events(request.app.state.runtime, owner_id, confirmed)


@router.get("/visits")
def get_visits(request: Request):
    """作用：只列出已确认到访。
    输入：request。
    输出：到访。
    """
    owner_id, _csrf = _owner(request)
    return list_visits(request.app.state.runtime, owner_id)
