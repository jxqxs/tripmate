"""旅行查询、规则计算、快照和途牛连接入口。"""
import uuid  # 连接编号

from fastapi import APIRouter, Request  # 读取会话和请求体
from fastapi.responses import HTMLResponse  # 浏览器回调给人看的结果页
from pydantic import BaseModel, Field  # 限制请求字段

from app.mcp.guard import halt_pagination, review_tools  # 审批清单求交，重复游标停翻页
from app.oauth.flow import disconnect, finish_auth, start_auth  # 途牛授权、回调和断开
from app.oauth.store import list_connections  # 连接状态不含令牌
from app.rules.travel import BudgetRequest, WindowRequest, check_visit_window, summarize_trip_cost  # 自研规则
from app.services.trips import TripError, require_csrf, session_from_cookie  # 登录和 CSRF
from app.tools.gateway import lookup  # 七类查询
from app.tools.snapshot import build_snapshot  # 共享快照

router = APIRouter(prefix="/api/v1")  # 与其他接口共用前缀


class LookupDraft(BaseModel):
    """一次规范查询。"""
    operation: str  # weather、poi、nearby、detail、walking/driving/transit/bicycling、train 或 hotel
    params: dict = Field(default_factory=dict)  # 规范参数
    trip_id: str | None = None  # 可空
    plan_revision: int | None = None  # 可空
    consent_revision: int | None = None  # 可空


class SnapshotDraft(BaseModel):
    """组装共享快照。"""
    scene: str = "unknown"  # 当前场景
    place_confidence: str = "user_confirmed"  # 地点把握
    time_available_min: int | None = None  # 可用分钟
    presence: str = "current"  # 当前位置
    signals: list[str] = Field(default_factory=list)  # 信号
    weather: dict | None = None  # 已查到的天气
    material_counts: dict = Field(default_factory=dict)  # 素材计数
    sources: list[str] = Field(default_factory=list)  # 来源
    trip_id: str | None = None  # 可空
    plan_revision: int | None = None  # 可空
    consent_revision: int | None = None  # 可空


class ReviewDraft(BaseModel):
    """复核远端工具清单。"""
    discovered: list[str] = Field(default_factory=list)  # 发现到的工具名
    schemas: dict[str, dict] = Field(default_factory=dict)  # 远端声明的输入结构，可空
    cursors: list[str] = Field(default_factory=list)  # 翻页游标，用于检查重复页


class TuniuStart(BaseModel):
    """开始一次途牛授权。"""
    resource: str  # train 或 hotel


def _owner(request: Request):
    """作用：从会话找回登录用户。
    输入：request 为当前请求。
    输出：用户编号和 CSRF 哈希。未登录时抛出 401。
    """
    found = session_from_cookie(request.app.state.runtime.engine, request.cookies.get("tm_session"))  # 读取会话
    if found is None:
        raise TripError(401, "UNAUTHENTICATED")  # 未登录不能查旅行工具
    return found  # 用户编号和 CSRF


def _writer(request: Request) -> uuid.UUID:
    """作用：确认写操作已登录且 CSRF 正确。
    输入：request 为当前请求。
    输出：用户编号。
    """
    owner_id, csrf_hash = _owner(request)  # 先登录
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)  # 写操作核对 CSRF
    return owner_id  # 归属只来自会话


@router.post("/lookups")
def post_lookup(request: Request, body: LookupDraft):
    """作用：执行一次天气、地点、步行或票务查询。
    输入：request 为当前请求；body 含操作和规范参数。
    输出：统一查询结果。
    """
    owner_id = _writer(request)  # 查询会消耗配额，要求 CSRF
    key = request.headers.get("idempotency-key", "").strip()  # 幂等键
    return lookup(request.app.state.runtime, owner_id, body.model_dump(), key)  # 网关负责缓存和合并


@router.post("/rules/window")
def post_window(request: Request, body: WindowRequest):
    """作用：计算到访窗口是否放得下。
    输入：request 为当前请求；body 为时间窗参数。
    输出：fits、conflict 或 unknown。
    """
    _writer(request)  # 需要登录
    return check_visit_window(body).model_dump()  # 与验证包同一规则


@router.post("/rules/cost")
def post_cost(request: Request, body: BudgetRequest):
    """作用：汇总已知费用。
    输入：request 为当前请求；body 为预算和各项费用。
    输出：已知合计和余额。
    """
    _writer(request)  # 需要登录
    return summarize_trip_cost(body).model_dump()  # 缺价时余额为空


@router.post("/context/snapshot")
def post_snapshot(request: Request, body: SnapshotDraft):
    """作用：组装本轮共享快照。
    输入：request 为当前请求；body 为场景和已有结果。
    输出：快照。
    """
    owner_id = _writer(request)  # 快照绑定当前账号
    return build_snapshot(request.app.state.runtime, owner_id, body.model_dump())  # 普通字段不触发工具


@router.post("/mcp/review")
def post_review(request: Request, body: ReviewDraft):
    """作用：复核发现到的工具，阻断名单外和下单工具。
    输入：request 为当前请求；body 为发现清单。
    输出：放行和阻断名单。
    """
    _writer(request)  # 需要登录
    approved = {
        "weather", "poi", "nearby", "detail", "walking", "driving", "transit", "bicycling",
        "searchLowestPriceTrain", "queryTrainDetail",
        "tuniuHotelSearch", "tuniuHotelDetail",
        "check_visit_window", "summarize_trip_cost",
    }  # 审批过的只读工具
    request.app.state.runtime.discovered_tools = list(body.discovered)  # 记下本次清单
    reviewed = review_tools(body.discovered, approved, body.schemas)  # 新增下单、同名或漂移进入 blocked
    request.app.state.runtime.blocked_tools = list(reviewed.get("blocked") or [])
    request.app.state.runtime.paused_tools = list(reviewed.get("paused") or [])
    if body.cursors:
        reviewed["pagination"] = halt_pagination(body.cursors)  # 重复游标停止翻页
    return reviewed  # 不含订单请求


@router.post("/oauth/tuniu/start")
def post_tuniu_start(request: Request, body: TuniuStart):
    """作用：开始途牛连接。关闭时返回未连接，打开后返回授权跳转地址。
    输入：request 为当前请求；body.resource 为 train 或 hotel。
    输出：未连接状态，或 pending 与 authorization_url。
    """
    owner_id = _writer(request)  # 发起授权要求登录和 CSRF
    return start_auth(request.app.state.runtime, owner_id, request.cookies.get("tm_session"), body.resource)  # 绑定当前会话


@router.get("/oauth/tuniu/callback")
def get_tuniu_callback(request: Request, state: str = "", code: str = "", error: str = "", iss: str = ""):
    """作用：处理途牛回调。不要求 CSRF 头，靠一次性 state 和当前会话核对。
    输入：request 为当前请求；state、code、error、iss 为回调查询参数。
    输出：连接状态。不返回令牌。
    """
    accept = request.headers.get("accept", "")  # 浏览器跳转通常要 HTML
    browser = "text/html" in accept  # 浏览器展示错误也要是页面，不是裸 JSON
    try:
        owner_id, _csrf_hash = _owner(request)  # 回调必须能对应到登录会话，但不要求 CSRF 头
        result = finish_auth(
            request.app.state.runtime,
            owner_id,
            request.cookies.get("tm_session"),
            {"state": state, "code": code, "error": error, "iss": iss},
        )  # 成功或拒绝都只回状态
    except TripError as exc:
        if not browser:
            raise
        runtime = request.app.state.runtime
        app_origin = ""
        if runtime.tuniu_redirect:
            from urllib.parse import urlsplit
            parts = urlsplit(runtime.tuniu_redirect)
            if parts.scheme and parts.netloc:
                app_origin = f"{parts.scheme}://{parts.netloc}"
        hint = "这次授权没有完成：浏览器没有带上同一站点的登录会话。"
        if app_origin:
            hint += f"请直接打开 <a href='{app_origin}/'>{app_origin}</a> 登录后，再到「我的 → 服务连接」重新点连接。"
        if exc.code == "OAUTH_STATE":
            hint = "这次授权链接已失效，或不是从当前登录发起的。请回到「我的 → 服务连接」重新点连接。" + (
                f"如果页面不在 <a href='{app_origin}/'>{app_origin}</a>，请改从那里打开。" if app_origin else ""
            )
        body = (
            "<!doctype html><meta charset=utf-8><title>途牛连接结果</title>"
            f"<p>{hint}</p><p>错误类别 {exc.code}</p>"
            "<p><a href='/oauth/tuniu'>打开连接页</a></p>"
        )
        return HTMLResponse(body, status_code=exc.status)  # 不回显授权码、state 和令牌
    if browser:
        status = str(result.get("status") or "")  # 只展示连接状态
        resource = str(result.get("resource") or "")  # 火车或酒店
        body = (
            "<!doctype html><meta charset=utf-8><title>途牛连接结果</title>"
            f"<p>状态 {status}</p><p>资源 {resource}</p>"
            "<p><a href='/'>返回 TripMate</a> · <a href='/oauth/tuniu'>返回连接页</a></p>"
        )  # 不回显授权码、state 和令牌
        return HTMLResponse(body)  # 给人看的回调结果
    return result  # 接口调用仍返回 JSON


@router.get("/connections")
def get_connections(request: Request):
    """作用：查询当前用户的途牛连接状态。
    输入：request 为当前请求。
    输出：连接列表，不含令牌。
    """
    owner_id, _csrf_hash = _owner(request)  # 只看自己的连接
    runtime = request.app.state.runtime  # 运行期配置
    oauth_page = ""  # 与回调同源的登录授权页，避免本机地址会话 Cookie 对不上
    if runtime.tuniu_redirect:
        from urllib.parse import urlsplit  # 只取回调同源地址
        parts = urlsplit(runtime.tuniu_redirect)  # 回调地址已在启动时校验
        if parts.scheme and parts.netloc:
            oauth_page = f"{parts.scheme}://{parts.netloc}/oauth/tuniu"
    return {"items": list_connections(runtime, owner_id), "oauth_page": oauth_page}  # 状态列表


@router.delete("/connections/{connection_id}")
def delete_connection(connection_id: uuid.UUID, request: Request):
    """作用：撤销一条外部连接。火车和酒店分开断开。
    输入：connection_id 为连接编号；request 为当前请求。
    输出：撤销结果。
    """
    owner_id = _writer(request)  # 只能撤自己的连接
    return disconnect(request.app.state.runtime, owner_id, connection_id)  # 本地先冻结，再尝试远端撤销
