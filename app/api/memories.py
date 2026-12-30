"""记忆的查看、确认、更正、删除和问答。"""
import uuid  # 路径里的记忆编号
from datetime import date  # 当天覆盖使用日期

from fastapi import APIRouter, Request  # 读取会话和请求体
from pydantic import BaseModel  # 限制请求字段

from app.memory.context import assemble  # 长上下文拼接
from app.memory.service import ask, confirm, delete, effective, history, list_memories, propose, rebuild_summary, revise, set_day_override  # 记忆服务
from app.services.trips import TripError, require_csrf, session_from_cookie  # 登录和 CSRF

router = APIRouter(prefix="/api/v1")  # 与其他接口共用前缀


class MemoryDraft(BaseModel):
    """一条候选记忆。确认前不会生效。"""
    kind: str  # preference、travel_fact、short_term 或 relation
    key: str  # 偏好键
    value: str  # 内容
    scope: str = "long_term"  # 默认长期
    source_ref: str | None = None  # 可空，空则由服务端生成


class MemoryPatch(BaseModel):
    """更正内容。提交后仍是候选，需要再次确认。"""
    value: str  # 新内容


class OverrideDraft(BaseModel):
    """当天指令。只覆盖指定日期。"""
    key: str  # 偏好键
    value: str  # 当天值
    on_date: date  # 覆盖日期
    source_ref: str = "day-override"  # 来源


class AskDraft(BaseModel):
    """用已确认记忆回答问题。"""
    query: str  # 问题
    on_date: date | None = None  # 可指定日期


class ContextDraft(BaseModel):
    """检查本轮上下文是否保住更正。"""
    query: str  # 本轮问题
    recent: list[str] = []  # 近几轮
    summary: str = ""  # 摘要
    correction: str = ""  # 必须保留的更正


def _owner(request: Request):
    """作用：从会话找回登录用户。
    输入：request 为当前请求。
    输出：用户编号和 CSRF 哈希。未登录时抛出 401。
    """
    found = session_from_cookie(request.app.state.runtime.engine, request.cookies.get("tm_session"))  # 读取会话
    if found is None:
        raise TripError(401, "UNAUTHENTICATED")  # 未登录不能看记忆
    return found  # 用户编号和 CSRF


def _writer(request: Request) -> uuid.UUID:
    """作用：确认写操作已登录且 CSRF 正确。
    输入：request 为当前请求。
    输出：用户编号。
    """
    owner_id, csrf_hash = _owner(request)  # 先登录
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)  # 写操作核对 CSRF
    return owner_id  # 归属只来自会话


@router.get("/memories")
def get_memories(request: Request):
    """作用：列出候选和有效记忆。
    输入：request 为当前请求。
    输出：记忆列表。
    """
    owner_id, _csrf = _owner(request)  # 读取也要登录
    return list_memories(request.app.state.runtime, owner_id)  # 只返回自己的记忆


@router.post("/memories")
def post_memory(request: Request, body: MemoryDraft):
    """作用：提出一条候选记忆。
    输入：request 为当前请求；body 为候选内容。
    输出：候选记录。
    """
    owner_id = _writer(request)  # 写保护
    return propose(request.app.state.runtime, owner_id, body.model_dump())  # 未确认前不生效


@router.post("/memories/{memory_id}/confirm")
def post_confirm(memory_id: uuid.UUID, request: Request):
    """作用：确认候选，使其成为当前有效版本。
    输入：memory_id 为候选编号；request 为当前请求。
    输出：生效后的记忆。
    """
    owner_id = _writer(request)  # 写保护
    return confirm(request.app.state.runtime, owner_id, memory_id)  # 旧版本同时退出


@router.patch("/memories/{memory_id}")
def patch_memory(memory_id: uuid.UUID, request: Request, body: MemoryPatch):
    """作用：提出更正候选。
    输入：memory_id 为原记忆；request 为当前请求；body 为新内容。
    输出：更正候选。
    """
    owner_id = _writer(request)  # 写保护
    return revise(request.app.state.runtime, owner_id, memory_id, body.value)  # 确认前旧值仍有效


@router.delete("/memories/{memory_id}")
def delete_memory(memory_id: uuid.UUID, request: Request):
    """作用：删除记忆并阻止旧值回流。
    输入：memory_id 为记忆编号；request 为当前请求。
    输出：删除结果。
    """
    owner_id = _writer(request)  # 写保护
    return delete(request.app.state.runtime, owner_id, memory_id)  # 撤销来源并清缓存


@router.get("/memories/{memory_id}/history")
def get_history(memory_id: uuid.UUID, request: Request):
    """作用：回查修订历史和来源。
    输入：memory_id 为记忆编号；request 为当前请求。
    输出：历史版本。
    """
    owner_id, _csrf = _owner(request)  # 读取要登录
    return history(request.app.state.runtime, owner_id, memory_id)  # 含已替换版本


@router.post("/memories/day-override")
def post_override(request: Request, body: OverrideDraft):
    """作用：写入只覆盖当天的指令。
    输入：request 为当前请求；body 为键、值、日期和来源。
    输出：覆盖结果和未改动的长期偏好。
    """
    owner_id = _writer(request)  # 写保护
    return set_day_override(request.app.state.runtime, owner_id, body.key, body.value, body.on_date, body.source_ref)  # 不改长期记忆


@router.get("/memories/effective")
def get_effective(request: Request, key: str, on_date: date):
    """作用：读取某一天实际采用的值。
    输入：request 为当前请求；key 为偏好键；on_date 为日期。
    输出：有效值。
    """
    owner_id, _csrf = _owner(request)  # 读取要登录
    return effective(request.app.state.runtime, owner_id, key, on_date)  # 当天指令优先


@router.post("/memories/ask")
def post_ask(request: Request, body: AskDraft):
    """作用：用已确认记忆回答问题。
    输入：request 为当前请求；body 为问题和可选日期。
    输出：回答和版本。
    """
    owner_id = _writer(request)  # 问答会读取个人记忆，要求 CSRF
    return ask(request.app.state.runtime, owner_id, body.query, body.on_date)  # 删除后的旧值不会出现


@router.get("/memories/summary")
def get_summary(request: Request):
    """作用：按仍有效的记忆重建摘要。
    输入：request 为当前请求。
    输出：摘要。
    """
    owner_id, _csrf = _owner(request)  # 读取要登录
    return rebuild_summary(request.app.state.runtime, owner_id)  # 旧值不进入摘要


@router.post("/memories/context")
def post_context(request: Request, body: ContextDraft):
    """作用：按预算拼接本轮上下文。
    输入：request 为当前请求；body 为问题、近况、摘要和更正。
    输出：各段文字和长度。
    """
    owner_id = _writer(request)  # 会读取个人记忆
    return assemble(request.app.state.runtime, owner_id, body.query, body.recent, body.summary, body.correction)  # 更正必须保留
