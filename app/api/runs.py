"""模型调用入口。客户端不能指定归属，费用未知时成本为空。"""
import re  # 操作号只允许安全字符，避免它被写进 Redis 键时带上特殊符号
import uuid  # 根任务编号按 UUID 解析

from fastapi import APIRouter, Request  # 从请求里拿 Cookie 和运行期对象
from pydantic import BaseModel  # 请求体多出来的字段不会进网关

from app.ai.gateway import execute  # 真正的扣额度和发送都在网关里
from app.services.trips import TripError, require_csrf, session_from_cookie  # 登录、CSRF 和统一错误

router = APIRouter(prefix="/api/v1")  # 和会话、旅行共用前缀
OPERATIONS = {"short", "plan", "vision", "embed", "art"}  # 网关认识的操作。别的名字直接 422


class RunDraft(BaseModel):
    """一次模型调用的输入。模型名不在这里，避免客户端自己换模型。"""
    task: str  # chat、planning、exploration、journal、mixed 之一
    operation: str  # 上面五个操作之一
    operation_id: str  # 调用方给出的稳定编号，用来重放
    text: str = ""  # 单条文本。向量可以改用 texts
    texts: list[str] = []  # 向量的一批文本。空列表表示不用这个字段
    allowed_ids: list[str] = []  # 允许引用的编号。不接受图片正文
    root_run_id: uuid.UUID | None = None  # 空则网关新建根任务
    consent: bool = False  # 看图必须显式为真


def _owner(request: Request):
    """作用：从会话 Cookie 找回用户。
    输入：request 为当前 HTTP 请求。
    输出：用户编号和 CSRF 哈希。没有会话时抛出 401。
    """
    found = session_from_cookie(request.app.state.runtime.engine, request.cookies.get("tm_session"))  # Cookie 名是 tm_session
    if found is None:
        raise TripError(401, "UNAUTHENTICATED")  # 不说明账号是否存在
    return found  # 用户编号和 CSRF 哈希


@router.post("/runs")
async def post_run(request: Request, body: RunDraft):
    """作用：提交一次模型调用。写操作要 CSRF，操作号要能放进缓存键。
    输入：request 为当前请求；body 为任务、操作、文本和可选根任务。
    输出：网关返回的结果字典。输入不合法时抛出 422。
    """
    owner_id, csrf_hash = _owner(request)  # 归属只来自会话
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)  # 头和会话里的 CSRF 不一致就是 403
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", body.operation_id):
        raise TripError(422, "INVALID_INPUT")  # 太长或带符号的操作号拒绝，不写入 Redis
    catalog = request.app.state.runtime.catalog  # 任务名必须在配置的额度表里
    if body.task not in catalog.budgets or body.operation not in OPERATIONS:
        raise TripError(422, "INVALID_INPUT")  # 未知任务或未知操作
    if len(body.text) > 4000 or len(body.texts) > 16:
        raise TripError(422, "INVALID_INPUT")  # 限制单次体积，避免一次请求塞进过多文本
    if body.operation == "embed" and not body.texts and not body.text:
        raise TripError(422, "INVALID_INPUT")  # 向量至少要有一条输入
    for ref in body.allowed_ids:
        if len(ref) > 80 or "base64" in ref.lower() or ref.startswith("data:"):
            raise TripError(422, "INVALID_INPUT")  # 引用只能是短编号，不能是图片数据
    return await execute(
        request.app.state.runtime,  # 引擎、Redis、传输和目录都在这里
        owner_id,  # 额度记在这个用户名下
        {
            "task": body.task,  # 决定四列上限
            "operation": body.operation,  # 决定扣哪一列、走哪个端口
            "operation_id": body.operation_id,  # 重放键
            "text": body.text,  # 单条输入
            "texts": body.texts,  # 向量批次
            "allowed_ids": body.allowed_ids,  # 引用白名单
            "root_run_id": body.root_run_id,  # 可空
            "consent": body.consent,  # 看图授权
        },
    )
