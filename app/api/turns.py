"""对话与站内提醒的 HTTP 入口。

客户端只能提交自己想说的话和想使用的角色。
归属来自登录会话，事实卡片来自数据库，这两项都不接受客户端覆盖。
"""
import uuid  # 路径和请求体里的编号都按 UUID 解析，非法字符串会在进业务前被拒绝
from datetime import datetime  # 提醒的到期时间用带时区的 ISO 时间

from fastapi import APIRouter, Request  # Request 用来拿 Cookie、CSRF 头和 runtime
from pydantic import BaseModel, Field  # 用模型限定请求体字段，多出来的字段不会进业务

from app.agents.companion.reminders import dispatch_due, schedule_reminder, set_consent
from app.agents.companion.service import chat_history, now_of, read_events, read_thread, submit_turn
from app.services.trips import TripError, require_csrf, session_from_cookie

router = APIRouter(prefix="/api/v1")  # 和会话、旅行、模型网关共用此前缀


class TurnDraft(BaseModel):
    """一轮对话的输入。trip_id、thread_id 都可以空，空则由服务端新建或保持不关联。"""
    text: str  # 用户原话。只用于意图识别和消息存档，不写入图检查点
    persona: str = "gentle"  # 不传时用温柔型。只接受配置里列出的角色
    trip_id: uuid.UUID | None = None  # 可选。传了就必须是当前用户自己的旅行
    thread_id: uuid.UUID | None = None  # 可选。续接已有会话；别人的线程会得到 404
    direct_action: dict | None = None  # 可选：前端明确的结构化操作（确认/拒绝/取消/选择/续推），不接受数据库字段
    media_ids: list[str] = Field(default_factory=list)  # 可选：随消息上传的图片编号，只接受已上传到本人素材库的图片


class ConsentDraft(BaseModel):
    """主动提醒开关。只包含这一项，避免这个接口顺手改掉别的授权。"""
    proactive: bool


class ReminderDraft(BaseModel):
    """新建一条站内提醒。due_at 是到期时刻，不是发送时刻。"""
    due_at: datetime


def _owner(request: Request):
    """作用：从 Cookie 找回登录用户。
    输入：request 为当前请求。
    输出：用户编号和 CSRF 哈希。没有会话时抛出 401。
    """
    found = session_from_cookie(request.app.state.runtime.engine, request.cookies.get("tm_session"))
    if found is None:
        raise TripError(401, "UNAUTHENTICATED")  # 统一错误体，由 main 里的异常处理器转成 JSON
    return found  # (用户编号, CSRF 哈希)。写操作还要再核对请求头里的 CSRF


@router.post("/turns")
async def post_turn(request: Request, body: TurnDraft):
    """作用：提交一轮对话。相同幂等键且正文相同则返回上一次结果。
    输入：request 为当前请求，须带 Idempotency-Key；body 含原话、角色和可选行程、线程。
    输出：这一轮的可见结果。
    """
    owner_id, csrf_hash = _owner(request)  # 先确认登录
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)  # 写操作核对 CSRF，不匹配是 403
    key = request.headers.get("idempotency-key", "").strip()  # 空键会在服务层变成 422
    return await submit_turn(
        request.app.state.runtime,  # 里面有数据库、模型网关、人设和图
        owner_id,  # 归属只用会话里的用户，不用请求体
        key,
        # 只把允许的请求字段送进服务层。卡片、金额和业务结果都不在这里
        {
            "text": body.text,
            "persona": body.persona,
            "trip_id": body.trip_id,
            "thread_id": body.thread_id,
            "direct_action": body.direct_action,
            "media_ids": body.media_ids,
        },
    )


@router.get("/chat/history")
def get_chat_history(
    request: Request,
    trip_id: uuid.UUID | None = None,
    thread_id: uuid.UUID | None = None,
    limit: int = 100,
    before_seq: int | None = None,
):
    """作用：按旅行或线程恢复聊天记录，支持往前翻更早的消息。
    输入：request、可选 trip_id/thread_id、limit 和 before_seq。
    输出：线程编号、当页消息、会话列表和是否还有更早记录。
    """
    owner_id, _csrf = _owner(request)
    return chat_history(
        request.app.state.runtime,
        owner_id,
        trip_id,
        thread_id=thread_id,
        limit=limit,
        before_seq=before_seq,
    )


@router.get("/threads/{thread_id}")
def get_thread(thread_id: uuid.UUID, request: Request):
    """作用：恢复一条会话。看不到的线程统一 404。
    输入：thread_id 为线程编号；request 为当前请求。
    输出：未折叠消息和图状态。
    """
    owner_id, _csrf = _owner(request)  # 读操作也要登录，但不使用 CSRF 哈希
    found = read_thread(request.app.state.runtime, owner_id, thread_id)
    if found is None:
        raise TripError(404, "NOT_FOUND")  # 不存在和不属于自己都是 404，避免靠状态码探出别人的编号
    return found  # 含最近可见消息、折叠来源，以及不含原话的图状态


@router.get("/runs/{run_id}/events")
def get_run_events(run_id: uuid.UUID, request: Request):
    """作用：读取一轮已经结束的结果。
    输入：run_id 为轮次编号；request 为当前请求。
    输出：只含一条 done 事件的字典。
    """
    owner_id, _csrf = _owner(request)
    found = read_events(request.app.state.runtime, owner_id, run_id)
    if found is None:
        raise TripError(404, "NOT_FOUND")
    return found  # events[].text 是已经检查过的可见短句，不是模型草稿


@router.post("/runs/{run_id}/cancel")
def post_cancel(run_id: uuid.UUID, request: Request):
    """作用：确认一轮已经结束，不再调用模型。
    输入：run_id 为轮次编号；request 为当前请求，须带 CSRF。
    输出：含 status 为 done 的字典。
    """
    owner_id, csrf_hash = _owner(request)
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)  # 取消是写操作
    found = read_events(request.app.state.runtime, owner_id, run_id)
    if found is None:
        raise TripError(404, "NOT_FOUND")  # 不能取消别人的轮次，也不能靠取消探出编号是否存在
    return {"run_id": str(run_id), "status": "done"}  # 已完成的轮次保持 done，不回滚已经展示的句子


@router.patch("/consents")
def patch_consent(request: Request, body: ConsentDraft):
    """作用：打开或关闭主动提醒。
    输入：request 为当前请求；body.proactive 为是否允许。
    输出：含 enabled 的字典。
    """
    owner_id, csrf_hash = _owner(request)
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)
    runtime = request.app.state.runtime
    return set_consent(runtime.engine, owner_id, runtime.environment, body.proactive)


@router.post("/reminders")
def post_reminder(request: Request, body: ReminderDraft):
    """作用：登记一条到点后再判断的提醒。
    输入：request 为当前请求；body.due_at 为到期时刻。
    输出：含 reminder_id 的字典。
    """
    owner_id, csrf_hash = _owner(request)
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)
    runtime = request.app.state.runtime
    return schedule_reminder(runtime.engine, owner_id, runtime.environment, body.due_at)


@router.post("/reminders/dispatch")
def post_dispatch(request: Request):
    """作用：领取当前用户到点的提醒。
    输入：request 为当前请求。时刻来自可替换时钟或上海当前时间。
    输出：含 sent、held、suppressed 的字典。
    """
    owner_id, csrf_hash = _owner(request)
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)
    runtime = request.app.state.runtime
    # now_of 优先用测试注入的 runtime.clock，否则取 Asia/Shanghai 的现在
    return dispatch_due(runtime.engine, owner_id, runtime.environment, now_of(runtime))
