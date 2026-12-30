"""奇遇建议、动作、素材授权和徽章。"""
import uuid  # 路径里的任务和旅行编号

from fastapi import APIRouter, Request  # 读取会话
from pydantic import BaseModel, Field  # 限制请求字段

from app.services.quests import (  # 业务
    apply_action,
    close_trip,
    current_quest,
    forget_preview,
    list_badge_records,
    list_badges,
    list_materials,
    present_quest,
    read_quest,
    revoke_material,
    save_material,
)
from app.services.trips import TripError, require_csrf, session_from_cookie  # 登录和 CSRF

router = APIRouter(prefix="/api/v1")  # 与其他接口共用前缀


class SuggestDraft(BaseModel):
    """一次奇遇建议。"""
    mode: str = "natural"  # natural、light 或 game
    trigger: str = "user_request"  # 用户点选或主动事件
    context: dict = Field(default_factory=dict)  # 现场条件，不能从地名推断
    preferences: dict = Field(default_factory=dict)  # 兴趣和禁忌
    blind_box: bool = False  # 旅行盲盒必须用户主动请求
    trip_id: str | None = None  # 可空


class ActionDraft(BaseModel):
    """推进任务状态。"""
    action: str  # accept、skip、confirm、complete、reveal、cancel


class MaterialDraft(BaseModel):
    """是否把短评加入手账。"""
    kind: str = "note"  # note、rating、observation
    text: str = ""  # 原话
    rating: int | None = None  # 1–10
    join_journal: bool = False  # 只聊聊时为假
    keep_note: bool = False  # 同意把小记留在旅行记录


def _owner(request: Request):
    """作用：从会话找回登录用户。
    输入：request 为当前请求。
    输出：用户编号和 CSRF 哈希。
    """
    found = session_from_cookie(request.app.state.runtime.engine, request.cookies.get("tm_session"))  # 读 Cookie
    if found is None:
        raise TripError(401, "UNAUTHENTICATED")  # 未登录
    return found


def _writer(request: Request) -> uuid.UUID:
    """作用：确认写操作已登录且 CSRF 正确。
    输入：request 为当前请求。
    输出：用户编号。
    """
    owner_id, csrf_hash = _owner(request)  # 先登录
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)  # 写操作核对 CSRF
    return owner_id


@router.post("/quests/suggest")
def post_suggest(request: Request, body: SuggestDraft):
    """作用：生成一条现场建议。真正展示后才进入已推荐。
    输入：request 与 body。
    输出：建议或空结果。
    """
    owner_id = _writer(request)  # 登录和 CSRF
    key = request.headers.get("idempotency-key", "").strip()  # 幂等键
    return present_quest(request.app.state.runtime, owner_id, key, body.model_dump())  # Skill 只读，服务负责入库


@router.get("/quests/active")
def get_active_quest(request: Request, trip_id: uuid.UUID | None = None):
    """作用：伴侣右栏当前奇遇。
    输入：request、可选 trip_id。
    输出：任务或空。
    """
    owner_id, _csrf = _owner(request)
    return {"quest": current_quest(request.app.state.runtime, owner_id, trip_id)}


@router.get("/quests/{quest_id}")
def get_quest(quest_id: uuid.UUID, request: Request):
    """作用：读取一条自己的任务。
    输入：quest_id 和 request。
    输出：任务字典。
    """
    owner_id, _csrf = _owner(request)  # 读取也要登录
    return read_quest(request.app.state.runtime, owner_id, quest_id)


@router.post("/quests/{quest_id}/actions")
def post_action(quest_id: uuid.UUID, request: Request, body: ActionDraft):
    """作用：接受、跳过、确认、揭晓或取消。
    输入：quest_id、request、body。
    输出：新状态和本次成就。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return apply_action(request.app.state.runtime, owner_id, quest_id, key, body.model_dump())


@router.post("/quests/{quest_id}/materials/revoke")
def post_revoke(quest_id: uuid.UUID, request: Request):
    """作用：移出手账，保留完成和成就。
    输入：quest_id、request。
    输出：joined 为假。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return revoke_material(request.app.state.runtime, owner_id, quest_id, key)


@router.get("/quests/{quest_id}/forget-preview")
def get_forget_preview(quest_id: uuid.UUID, request: Request):
    """作用：删除来源前的影响预览。
    输入：quest_id、request。
    输出：受影响手账和徽章。
    """
    owner_id, _csrf = _owner(request)
    return forget_preview(request.app.state.runtime, owner_id, quest_id)


@router.post("/quests/{quest_id}/materials")
def post_material(quest_id: uuid.UUID, request: Request, body: MaterialDraft):
    """作用：主动加入手账后才创建素材。
    输入：quest_id、request、body。
    输出：素材列表。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return save_material(request.app.state.runtime, owner_id, quest_id, key, body.model_dump())


@router.get("/quests/{quest_id}/materials")
def get_materials(quest_id: uuid.UUID, request: Request):
    """作用：列出该任务已授权素材。
    输入：quest_id 和 request。
    输出：素材列表。
    """
    owner_id, _csrf = _owner(request)
    return {"items": list_materials(request.app.state.runtime, owner_id, quest_id)}


@router.get("/badges")
def get_badges(request: Request, mode: str = "natural"):
    """作用：列出成就。游戏模式才作为徽章展示。
    输入：request 和 mode。
    输出：徽章列表。
    """
    owner_id, _csrf = _owner(request)
    return list_badges(request.app.state.runtime, owner_id, mode)


@router.get("/records")
def get_badge_records(request: Request, badge_id: str = ""):
    """作用：按成就编号回查有贡献的旅行和事件。
    输入：request、badge_id。
    输出：按旅行分组的来源。
    """
    owner_id, _csrf = _owner(request)
    if not badge_id:
        raise TripError(422, "INVALID_INPUT")
    return list_badge_records(request.app.state.runtime, owner_id, badge_id)


@router.post("/trips/{trip_id}/close")
def post_close(trip_id: uuid.UUID, request: Request):
    """作用：确认结束一次旅行。
    输入：trip_id 和 request。
    输出：旅行状态和初次启程。
    """
    owner_id = _writer(request)
    key = request.headers.get("idempotency-key", "").strip()
    return close_trip(request.app.state.runtime, owner_id, trip_id, key)
