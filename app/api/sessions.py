"""登录与注销。身份只从服务端会话得出。"""
from pydantic import BaseModel
from fastapi import APIRouter, Request, Response

from app.services.accounts import authenticate
from app.services.trips import TripError, login_token, logout, require_csrf, session_from_cookie

router = APIRouter(prefix="/api/v1")


class Credentials(BaseModel):
    username: str
    password: str


@router.post("/sessions")
def create_session(body: Credentials, request: Request, response: Response):
    """作用：校验口令后写入会话，并设置只读脚本的 Cookie。
    输入：body 为用户名和口令；request 提供数据库；response 用来写 Cookie。
    输出：含 csrf_token 的字典。失败时抛出 401 或 422。
    """
    username = body.username
    password = body.password
    if not username or not password:
        raise TripError(422, "INVALID_INPUT")
    owner_id = authenticate(request.app.state.runtime.engine, username, password)
    if owner_id is None:
        raise TripError(401, "UNAUTHENTICATED")
    token, csrf = login_token(request.app.state.runtime.engine, owner_id)
    response.set_cookie("tm_session", token, httponly=True, samesite="lax", secure=request.url.scheme == "https", path="/")
    return {"csrf_token": csrf}


@router.delete("/sessions/current")
def delete_session(request: Request, response: Response):
    """作用：撤销当前会话并清除 Cookie。
    输入：request 提供 Cookie 和 CSRF；response 用来删 Cookie。
    输出：含 signed_out 的字典。
    """
    token = request.cookies.get("tm_session")
    found = session_from_cookie(request.app.state.runtime.engine, token)
    if found is None or token is None:
        raise TripError(401, "UNAUTHENTICATED")
    owner_id, csrf_hash = found
    require_csrf(request.headers.get("x-csrf-token"), csrf_hash)
    logout(request.app.state.runtime.engine, owner_id, token)
    response.delete_cookie("tm_session", path="/")
    return {"status": "signed_out"}
