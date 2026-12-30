"""手账创建、编辑、增强、回滚和导出。"""
import uuid  # 路径编号

from fastapi import APIRouter, Request  # 登录会话
from fastapi.responses import JSONResponse, Response  # JSON 带 ETag；PNG 不走公开 URL
from pydantic import BaseModel, Field  # JSON 体

from app.journal.book import apply_patch, generate_book, latest_book_id, list_trip_records, preview_patch, undo_patch
from app.journal.moments import (
    apply_correct,
    capture_enabled,
    omit_moments,
    pin_moment,
    preview_correct,
    recall_moments,
    record_moments,
    record_quotes,
    set_capture,
    undo_last,
)
from app.journal.service import (
    apply_job,
    budget_snapshot,
    cancel_job,
    create_journal,
    export_journal,
    patch_journal,
    png_bytes,
    queue_enhancement,
    read_job,
    read_journal,
    restore_journal,
    run_job,
)
from app.services.trips import TripError, read_trip, require_csrf, session_from_cookie  # 登录和 CSRF

router = APIRouter(prefix="/api/v1")


class JournalDraft(BaseModel):
    """新建基础页。未建旅行也可以。"""
    media_ids: list[str] = Field(default_factory=list)
    original_note: str = ""
    template: str = "paper"
    date: str | None = None
    place_text: str = ""
    event_ids: list[str] = Field(default_factory=list)
    cancelled_places: list[str] = Field(default_factory=list)
    trip_id: str | None = None
    title: str = ""
    wash: bool = False
    compose: dict | None = None
    book: dict | None = None


class JournalPatch(BaseModel):
    """手工改字、换图或换模板。"""
    body: str | None = None
    companion_note: str | None = None
    template: str | None = None
    media_ids: list[str] | None = None
    items: list[dict] | None = None
    locked_fields: list[str] | None = None
    place_text: str | None = None
    wash: bool | None = None
    background_asset: str | None = None
    compose: dict | None = None
    book: dict | None = None


class EnhanceDraft(BaseModel):
    """排队一次文字或背景增强。"""
    kind: str
    style_version: str = "tm-paper-1"
    source_text: str | None = None
    visual_family: str | None = None


class ApplyDraft(BaseModel):
    """把已完成的作业应用到当前页。"""
    job_id: str


class RestoreDraft(BaseModel):
    """按历史修订创建新版本。"""
    revision: int


class ExportDraft(BaseModel):
    """导出指定修订。空则当前版。"""
    revision: int | None = None


class MomentDraft(BaseModel):
    """记下本轮原话。"""
    text: str
    source: str = "manual"
    pin: bool = False
    keep_whole: bool = False


class CaptureDraft(BaseModel):
    """随行记录开关。"""
    enabled: bool = True


class PinDraft(BaseModel):
    """必写选择。"""
    pinned: bool = True


class BookDraft(BaseModel):
    """生成这趟旅行的手账。"""
    text: str = ""
    may_generate: bool = True


class PatchPreviewDraft(BaseModel):
    """聊天改稿预览。"""
    text: str


class PatchApplyDraft(BaseModel):
    """确认改稿。"""
    preview: dict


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


@router.post("/journals", status_code=201)
def post_journal(request: Request, body: JournalDraft):
    """作用：生成可编辑基础页。
    输入：request、body。
    输出：手账。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return create_journal(request.app.state.runtime, owner_id, key, body.model_dump())


@router.get("/journals/{journal_id}")
def get_journal(journal_id: uuid.UUID, request: Request):
    """作用：读取当前修订。
    输入：journal_id、request。
    输出：手账。
    """
    owner_id, _csrf = _owner(request)
    payload = read_journal(request.app.state.runtime, owner_id, journal_id)
    return JSONResponse(payload, headers={"ETag": f'"{payload["revision"]}"'})


@router.patch("/journals/{journal_id}")
def patch_one(journal_id: uuid.UUID, request: Request, body: JournalPatch):
    """作用：保存手工编辑。
    输入：journal_id、request、body。If-Match 必须等于当前版本。
    输出：新手账。
    """
    owner_id = _writer(request)
    return patch_journal(
        request.app.state.runtime,
        owner_id,
        journal_id,
        request.headers.get("if-match"),
        body.model_dump(exclude_unset=True),
    )


@router.post("/journals/{journal_id}/enhancements", status_code=202)
def post_enhance(journal_id: uuid.UUID, request: Request, body: EnhanceDraft):
    """作用：排队增强，此时不覆盖当前页。
    输入：journal_id、request、body。
    输出：作业。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return queue_enhancement(
        request.app.state.runtime,
        owner_id,
        journal_id,
        key,
        request.headers.get("if-match"),
        body.kind,
        body.style_version,
        body.source_text,
        body.visual_family,
    )


@router.post("/journals/{journal_id}/enhancements/{job_id}/run")
async def post_enhance_run(journal_id: uuid.UUID, job_id: uuid.UUID, request: Request):
    """作用：worker 发送前再核对取消、授权和版本。
    输入：journal_id、job_id、request。
    输出：作业。
    """
    owner_id = _writer(request)
    job = await run_job(request.app.state.runtime, owner_id, job_id)
    if str(job["journal_id"]) != str(journal_id):
        raise TripError(404, "NOT_FOUND")
    return job


@router.post("/journals/{journal_id}/apply")
def post_apply(journal_id: uuid.UUID, request: Request, body: ApplyDraft):
    """作用：仅在用户明确应用时产生新版本。
    输入：journal_id、request、body。
    输出：当前页或备选。
    """
    owner_id = _writer(request)
    return apply_job(
        request.app.state.runtime,
        owner_id,
        journal_id,
        request.headers.get("if-match"),
        uuid.UUID(body.job_id),
    )


@router.post("/journals/{journal_id}/restore")
def post_restore(journal_id: uuid.UUID, request: Request, body: RestoreDraft):
    """作用：回滚创建新版本。
    输入：journal_id、request、body。
    输出：新手账。
    """
    owner_id = _writer(request)
    return restore_journal(
        request.app.state.runtime,
        owner_id,
        journal_id,
        request.headers.get("if-match"),
        body.revision,
    )


@router.post("/journals/{journal_id}/exports")
def post_export(journal_id: uuid.UUID, request: Request, body: ExportDraft):
    """作用：导出 1080×1440 PNG 元数据。
    输入：journal_id、request、body。
    输出：尺寸、警告和图层框。
    """
    owner_id = _writer(request)
    return export_journal(request.app.state.runtime, owner_id, journal_id, body.revision)


@router.get("/journals/{journal_id}/png")
def get_png(journal_id: uuid.UUID, request: Request, revision: int | None = None):
    """作用：私有读取成品 PNG。
    输入：journal_id、request、revision。
    输出：PNG 字节。
    """
    owner_id, _csrf = _owner(request)
    data = png_bytes(request.app.state.runtime, owner_id, journal_id, revision)
    return Response(data, media_type="image/png")


@router.get("/journals/{journal_id}/budget")
def get_budget(journal_id: uuid.UUID, request: Request):
    """作用：该页生图预留和发送次数。
    输入：journal_id、request。
    输出：金额快照。
    """
    owner_id, _csrf = _owner(request)
    return budget_snapshot(request.app.state.runtime, owner_id, journal_id)


@router.get("/jobs/{job_id}")
def get_job(job_id: uuid.UUID, request: Request):
    """作用：读取增强作业。
    输入：job_id、request。
    输出：作业。
    """
    owner_id, _csrf = _owner(request)
    return read_job(request.app.state.runtime, owner_id, job_id)


@router.post("/jobs/{job_id}/cancel")
def post_cancel(job_id: uuid.UUID, request: Request):
    """作用：发送前取消。
    输入：job_id、request。
    输出：作业。
    """
    owner_id = _writer(request)
    return cancel_job(request.app.state.runtime, owner_id, job_id)


@router.post("/trips/{trip_id}/journal/moments")
def post_moments(trip_id: uuid.UUID, request: Request, body: MomentDraft):
    """作用：记下本轮连续原话。
    输入：trip_id、request、body。
    输出：记忆条目。
    """
    owner_id = _writer(request)
    runtime = request.app.state.runtime
    if body.keep_whole:
        quote = (body.text or "").strip()
        return record_quotes(runtime, owner_id, trip_id, [quote] if quote else [], source=body.source, pin=body.pin)
    return record_moments(runtime, owner_id, trip_id, body.text, source=body.source, pin=body.pin)


@router.get("/trips/{trip_id}/journal/moments")
def get_moments(trip_id: uuid.UUID, request: Request, q: str = "", view: str = "", ids: str = ""):
    """作用：按视图召回这趟原话。
    输入：trip_id、request、q、view、ids。
    输出：时间线。
    """
    owner_id, _csrf = _owner(request)
    wanted = [item.strip() for item in ids.split(",") if item.strip()]
    return recall_moments(request.app.state.runtime, owner_id, trip_id, q, view=view, ids=wanted or None)


@router.get("/trips/{trip_id}/journal/capture")
def get_capture(trip_id: uuid.UUID, request: Request):
    """作用：读取这趟随行记录开关。
    输入：trip_id、request。
    输出：开关。
    """
    owner_id, _csrf = _owner(request)
    enabled = capture_enabled(request.app.state.runtime, owner_id, trip_id)
    return {"trip_id": str(trip_id), "enabled": enabled}


@router.post("/trips/{trip_id}/journal/capture")
def post_capture(trip_id: uuid.UUID, request: Request, body: CaptureDraft):
    """作用：打开或关闭随行记录。
    输入：trip_id、request、body。
    输出：开关。
    """
    owner_id = _writer(request)
    return set_capture(request.app.state.runtime, owner_id, trip_id, body.enabled)


@router.post("/trips/{trip_id}/journal/moments/undo")
def post_undo(trip_id: uuid.UUID, request: Request):
    """作用：撤销最近一次随行记录。
    输入：trip_id、request。
    输出：撤销结果。
    """
    owner_id = _writer(request)
    return undo_last(request.app.state.runtime, owner_id, trip_id)


@router.post("/trips/{trip_id}/journal/moments/{moment_id}/pin")
def post_pin(trip_id: uuid.UUID, moment_id: str, request: Request, body: PinDraft):
    """作用：标记或取消必写。
    输入：trip_id、moment_id、request、body。
    输出：条目。
    """
    owner_id = _writer(request)
    return pin_moment(request.app.state.runtime, owner_id, trip_id, moment_id, body.pinned)


@router.post("/trips/{trip_id}/journal/moments/omit")
def post_omit(trip_id: uuid.UUID, request: Request, body: MomentDraft):
    """作用：从手账拿掉匹配原话，保留完成记录。
    输入：trip_id、request、body。
    输出：省略结果。
    """
    owner_id = _writer(request)
    return omit_moments(request.app.state.runtime, owner_id, trip_id, body.text)


@router.post("/trips/{trip_id}/journal/moments/correct-preview")
def post_correct_preview(trip_id: uuid.UUID, request: Request, body: MomentDraft):
    """作用：预览更正旅行原话，此时不写库。
    输入：trip_id、request、body。
    输出：修改前后。
    """
    owner_id = _writer(request)
    return preview_correct(request.app.state.runtime, owner_id, trip_id, body.text)


@router.post("/trips/{trip_id}/journal/moments/correct-apply")
def post_correct_apply(trip_id: uuid.UUID, request: Request, body: PatchApplyDraft):
    """作用：用户确认后更正原话。
    输入：trip_id、request、body。
    输出：更正结果。
    """
    owner_id = _writer(request)
    return apply_correct(request.app.state.runtime, owner_id, trip_id, body.preview)


@router.get("/trips/{trip_id}/journal")
def get_trip_journal(trip_id: uuid.UUID, request: Request):
    """作用：读取这趟最近一本手账。没有书时 404，页面显示空状态。
    输入：trip_id、request。
    输出：手账视图。
    """
    owner_id, _csrf = _owner(request)
    runtime = request.app.state.runtime
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    journal_id = latest_book_id(runtime, owner_id, trip_id)
    if journal_id is None:
        raise TripError(404, "NOT_FOUND")
    payload = read_journal(runtime, owner_id, journal_id)
    return JSONResponse(payload, headers={"ETag": f'"{payload["revision"]}"'})


class LoopDecisionDraft(BaseModel):
    """手账卡决定。只接受 accept 或 reject。"""
    decision: str


@router.post("/trips/{trip_id}/loop-journal/{card_id}/decisions")
async def post_loop_journal_decision(trip_id: uuid.UUID, card_id: str, request: Request, body: LoopDecisionDraft):
    """作用：确认或拒绝一张手账卡。对象和来源只从服务端待决记录读取。
    输入：trip_id、card_id、decision、幂等键。
    输出：决定结果。
    """
    owner_id = _writer(request)
    if read_trip(request.app.state.runtime.engine, owner_id, request.app.state.runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    from app.agents.loop.confirm import decide_journal_card

    return await decide_journal_card(
        request.app.state.runtime,
        owner_id,
        trip_id,
        card_id,
        body.decision,
        request.headers.get("idempotency-key", "").strip(),
    )


@router.get("/trips/{trip_id}/pending-cards")
def get_pending_cards(trip_id: uuid.UUID, request: Request):
    """作用：重连后读回尚未决定的行程卡和手账卡。
    输入：trip_id、request。
    输出：待确认卡片。
    """
    owner_id, _csrf = _owner(request)
    runtime = request.app.state.runtime
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    from app.services.pending_cards import read_pending

    pending = read_pending(runtime, owner_id, trip_id) or {}
    card = pending.get("journal_card") or {}
    if card.get("status") in {"accepted", "rejected"}:
        pending = dict(pending)
        pending.pop("journal_card", None)
    return pending


@router.post("/trips/{trip_id}/journal/book")
async def post_book(trip_id: uuid.UUID, request: Request, body: BookDraft):
    """作用：生成这趟旅行的手账。
    输入：trip_id、request、body。
    输出：含 book 的手账。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return await generate_book(request.app.state.runtime, owner_id, trip_id, key, body.model_dump())


@router.get("/trips/{trip_id}/records")
def get_trip_records(trip_id: uuid.UUID, request: Request, badge_id: str = ""):
    """作用：按旅行分组的到访、奇遇、原话和手账。
    输入：trip_id、request、可选 badge_id。
    输出：记录列表。
    """
    owner_id, _csrf = _owner(request)
    return list_trip_records(request.app.state.runtime, owner_id, trip_id, badge_id)


@router.post("/journals/{journal_id}/patch-preview")
async def post_patch_preview(journal_id: uuid.UUID, request: Request, body: PatchPreviewDraft):
    """作用：聊天改稿预览，此时不写库。
    输入：journal_id、request、body。
    输出：修改前后。
    """
    owner_id = _writer(request)
    return await preview_patch(request.app.state.runtime, owner_id, journal_id, body.text)


@router.post("/journals/{journal_id}/patch-apply")
def post_patch_apply(journal_id: uuid.UUID, request: Request, body: PatchApplyDraft):
    """作用：用户确认后应用展示层改动。
    输入：journal_id、request、body。
    输出：新手账。
    """
    owner_id = _writer(request)
    return apply_patch(
        request.app.state.runtime,
        owner_id,
        journal_id,
        request.headers.get("if-match"),
        body.preview,
    )


@router.post("/journals/{journal_id}/patch-undo")
def post_patch_undo(journal_id: uuid.UUID, request: Request):
    """作用：撤销上次手账展示层修改。
    输入：journal_id、request。
    输出：新手账。
    """
    owner_id = _writer(request)
    return undo_patch(
        request.app.state.runtime,
        owner_id,
        journal_id,
        request.headers.get("if-match"),
    )
