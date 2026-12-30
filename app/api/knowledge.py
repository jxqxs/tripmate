"""资料导入、撤销、检索和证据卡读取。导入只允许管理员。"""
import uuid  # 路径里的切片编号按 UUID 解析

from fastapi import APIRouter, Request  # 从请求读取会话、CSRF 和运行期对象
from pydantic import BaseModel, Field  # 限制请求体字段，多出来的内容不进业务

from app.retrieval.service import import_documents, read_chunk, revoke_document, search  # 入库和检索都在服务层
from app.services.trips import TripError, require_csrf, session_from_cookie  # 登录、CSRF 和统一错误

router = APIRouter(prefix="/api/v1")  # 与会话、旅行共用前缀


class ImportDraft(BaseModel):
    """一次导入的资料列表。归属和版本由服务端生成。"""
    documents: list[dict] = Field(default_factory=list)  # 每份资料至少包含标题、正文、资料键和出处


class RevokeDraft(BaseModel):
    """撤销一份公共资料。只接受稳定资料键。"""
    source_key: str  # 与入库时相同的资料键


class SearchDraft(BaseModel):
    """一次检索。城市和地点名可选，用来避免同名异城串用。"""
    query: str  # 用户问题
    city_key: str = ""  # 已知城市键时传入。空则从问题里识别
    place: str = ""  # 需要解析地点规则时传入地点名
    recall: str = "hybrid"  # lexical、vector 或 hybrid。默认混合
    cards_only: bool = False  # 评测只比较召回时为真


def _owner(request: Request):
    """作用：从会话 Cookie 找回登录用户。
    输入：request 为当前请求。
    输出：用户编号和 CSRF 哈希。没有会话时抛出 401。
    """
    found = session_from_cookie(request.app.state.runtime.engine, request.cookies.get("tm_session"))  # Cookie 名与登录接口一致
    if found is None:
        raise TripError(401, "UNAUTHENTICATED")  # 未登录不能检索，也不能导入
    return found  # 用户编号和 CSRF 哈希


def _write_guard(request: Request) -> uuid.UUID:
    """作用：确认写操作已经登录、CSRF 正确，并且带了幂等键。
    输入：request 为当前请求。
    输出：用户编号。
    """
    owner_id, csrf_hash = _owner(request)  # 先确认登录
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)  # 写操作核对 CSRF
    if not request.headers.get("idempotency-key", "").strip():
        raise TripError(422, "INVALID_INPUT")  # 导入和撤销都必须带幂等键
    return owner_id  # 归属只来自会话


@router.post("/knowledge/import")
async def post_import(request: Request, body: ImportDraft):
    """作用：管理员导入公共资料。
    输入：request 为当前请求；body 为资料列表。
    输出：导入、跳过和失败的数量。
    """
    owner_id = _write_guard(request)  # 登录、CSRF 和幂等键
    return await import_documents(request.app.state.runtime, owner_id, body.documents)  # 非管理员在服务层返回 403


@router.post("/knowledge/revoke")
def post_revoke(request: Request, body: RevokeDraft):
    """作用：管理员撤销一份公共资料。
    输入：request 为当前请求；body 含资料键。
    输出：撤销结果和知识库版本。
    """
    owner_id = _write_guard(request)  # 与导入相同的写保护
    return revoke_document(request.app.state.runtime, owner_id, body.source_key)  # 撤销后旧切片立即不可读


@router.post("/search")
async def post_search(request: Request, body: SearchDraft):
    """作用：按当前登录身份检索资料，返回答案和证据卡。
    输入：request 为当前请求；body 含问题以及可选的城市、地点。
    输出：检索结果。
    """
    owner_id, csrf_hash = _owner(request)  # 检索也要登录，避免匿名读取
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)  # 这是会消耗额度的写式调用，同样核对 CSRF
    return await search(
        request.app.state.runtime,
        owner_id,
        body.query,
        body.city_key,
        body.place,
        body.recall,
        body.cards_only,
    )  # 身份不从请求体读取


@router.get("/knowledge/chunks/{chunk_id}")
def get_chunk(chunk_id: uuid.UUID, request: Request):
    """作用：打开一条仍可见的证据卡。
    输入：chunk_id 为切片编号；request 为当前请求。
    输出：证据卡。不可见时返回 404。
    """
    owner_id, _csrf = _owner(request)  # 读取证据也要登录
    found = read_chunk(request.app.state.runtime, owner_id, chunk_id)  # 再次检查撤销、过期和归属
    if found is None:
        raise TripError(404, "NOT_FOUND")  # 旧引用和别人的资料都返回不存在
    return found  # 返回摘录和上游出处
