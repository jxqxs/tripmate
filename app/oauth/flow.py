"""途牛授权码流程：发起、回调、刷新和撤销。"""
import hashlib  # 会话绑定只存摘要
import json  # 待授权状态序列化
import logging  # 不写授权地址和令牌
import secrets  # 高随机 state
import uuid  # 连接编号
from datetime import datetime, timedelta, timezone  # 过期时间
from urllib.parse import urlencode  # 授权查询串

from mcp.client.auth.oauth2 import PKCEParameters  # 使用 MCP 1.29.0 的 S256 参数

from app.oauth.discover import discover_issuer, resource_url  # 已校验端点
from app.oauth.http import request  # 换票和撤销
from app.oauth.register import ensure_client  # 复用或注册客户端
from app.oauth.store import load_tokens, revoke_local, save_tokens  # 令牌持久化
from app.services.cache import redis_ready  # 待授权状态放 Redis
from app.services.trips import TripError  # 状态校验失败

log = logging.getLogger("tripmate.oauth")  # 只记阶段
STATE_TTL_S = 600  # 待授权状态 10 分钟
SCOPES = "capability:invoke offline_access"  # 基础调用加刷新


def _state_key(runtime, state: str) -> str:
    """作用：把 state 收成 Redis 键，键里不出现原文。
    输入：runtime 和 state。
    输出：Redis 键。
    """
    digest = hashlib.sha256(state.encode()).hexdigest()  # 摘要
    return f"tm:v5:{runtime.environment}:oauth:state:{digest}"  # 环境分开


def _session_digest(token: str | None) -> str:
    """作用：计算当前会话摘要，供回调核对。
    输入：token 为会话 Cookie，可空。
    输出：十六进制摘要。
    """
    if not token:
        raise TripError(401, "UNAUTHENTICATED")  # 没有会话就不能绑定
    return hashlib.sha256(token.encode()).hexdigest()  # 不保存会话原文


def tuniu_enabled(runtime) -> bool:
    """作用：判断当前进程是否允许途牛 live 授权和查询。
    输入：runtime 含档位、配置和临时覆盖。
    输出：允许为 True。
    """
    if runtime.profile != "live":
        return False  # fixture 永不打开途牛外呼
    force = getattr(runtime, "tuniu_force", None)  # 测试可强制打开模拟链路
    if force is not None:
        return bool(force)  # 测试覆盖
    flag = str(getattr(runtime, "tuniu_enable", "") or "").lower()  # 临时环境覆盖
    if flag in {"1", "true", "yes"}:
        return True  # 不改 config.ini 也能临时打开
    from configparser import ConfigParser  # 读取默认关闭开关
    from pathlib import Path  # 配置路径

    parser = ConfigParser(interpolation=None)  # 关闭插值
    parser.read(Path(runtime.config_path), encoding="utf-8")  # 读当前 ini
    return parser.getboolean("tools.tuniu", "enable_in_live")  # 默认仍是 false


def start_auth(runtime, owner_id: uuid.UUID, session_token: str | None, resource_name: str) -> dict:
    """作用：为当前用户发起一次途牛授权，返回跳转地址。
    输入：runtime、owner_id、session_token、resource_name。
    输出：含 authorization_url 和 resource 的字典。
    """
    if not tuniu_enabled(runtime):
        return {"status": "not_connected", "warnings": ["AUTH_REQUIRED"], "provider": "tuniu"}  # 关闭时保持未连接
    if not redis_ready(runtime.redis):
        raise TripError(503, "DEPENDENCY_UNAVAILABLE", True)  # 状态无处保存
    resource = resource_url(resource_name)  # 只允许火车或酒店
    meta = discover_issuer(runtime, resource_name)  # 授权端点来自发现
    client = ensure_client(runtime, resource_name)  # 复用或首次注册
    pkce = PKCEParameters.generate()  # S256 verifier 和 challenge
    state = secrets.token_urlsafe(32)  # 一次性 state
    pending = {
        "owner_id": str(owner_id),
        "session": _session_digest(session_token),
        "resource": resource,
        "resource_name": resource_name,
        "issuer": meta["issuer"],
        "client_id": client["client_id"],
        "redirect_uri": runtime.tuniu_redirect,
        "verifier": pkce.code_verifier,
        "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=STATE_TTL_S)).isoformat(),
    }  # 回调时逐项核对
    runtime.redis.set(_state_key(runtime, state), json.dumps(pending), ex=STATE_TTL_S)  # 短时保存
    query = urlencode({
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": runtime.tuniu_redirect,
        "scope": SCOPES,
        "state": state,
        "code_challenge": pkce.code_challenge,
        "code_challenge_method": "S256",
        "resource": resource,
    })  # 平台要求的 scope 和 resource
    log.info("oauth start resource=%s", resource_name)  # 不写完整授权 URL
    return {
        "status": "pending",
        "provider": "tuniu",
        "resource": resource_name,
        "authorization_url": meta["authorization_endpoint"] + "?" + query,  # 只回给当前前端
    }


def _consume_state(runtime, state: str) -> dict:
    """作用：原子取出并删除待授权状态，防止重放。
    输入：runtime 和回调里的 state。
    输出：待授权字典。缺失、过期或重放时抛错。
    """
    if not state or not redis_ready(runtime.redis):
        raise TripError(400, "OAUTH_STATE")  # 没有 state 或 Redis 不可用
    key = _state_key(runtime, state)  # 摘要键
    raw = runtime.redis.getdel(key)  # 一次性消费
    if not raw:
        raise TripError(400, "OAUTH_STATE")  # 过期、伪造或已经用过
    pending = json.loads(raw)  # 还原绑定信息
    if datetime.fromisoformat(pending["expires_at"]) <= datetime.now(timezone.utc):
        raise TripError(400, "OAUTH_STATE")  # 过期
    return pending  # 交给回调继续核对


def _token_request(runtime, meta: dict, client: dict, form: dict) -> dict:
    """作用：按表单编码向令牌端点换票或刷新。
    输入：runtime、meta、client、form。
    输出：令牌字典。失败时抛出 TOKEN_DENIED。
    """
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}  # 不能改成 JSON
    auth = None  # 默认公共客户端
    data = dict(form)  # 复制后再补客户端认证
    method = client.get("auth_method") or "none"  # 以注册结果为准
    if method == "client_secret_post" and client.get("client_secret"):
        data["client_id"] = client["client_id"]  # 表单里带客户端编号
        data["client_secret"] = client["client_secret"]  # 密钥只出现在出站请求
    elif method == "client_secret_basic" and client.get("client_secret"):
        auth = (client["client_id"], client["client_secret"])  # Basic 认证
    else:
        data["client_id"] = client["client_id"]  # none 也要带 client_id
    response = request(runtime, "POST", meta["token_endpoint"], data=data, headers=headers, auth=auth)  # 表单提交
    if response.status_code != 200:
        log.info("oauth token denied status=%s", response.status_code)  # 不写正文
        raise TripError(503, "TOKEN_DENIED")  # 换票失败
    try:
        payload = response.json()  # 令牌响应
    except ValueError as exc:
        raise TripError(503, "TOKEN_DENIED") from exc
    if not payload.get("access_token"):
        raise TripError(503, "TOKEN_DENIED")  # 没有访问令牌
    expires_in = int(payload.get("expires_in") or 0)  # 秒
    expires_at = None  # 可空
    if expires_in > 0:
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()  # 计算到期
    return {
        "access_token": payload["access_token"],
        "refresh_token": payload.get("refresh_token"),
        "token_type": payload.get("token_type") or "Bearer",
        "scope": payload.get("scope") or SCOPES,
        "expires_at": expires_at,
    }  # 明文只在本次调用链使用


def finish_auth(runtime, owner_id: uuid.UUID, session_token: str | None, params: dict) -> dict:
    """作用：处理途牛回调，换取并加密保存令牌。
    输入：runtime、owner_id、session_token、params 为回调查询参数。
    输出：连接状态。不返回令牌。
    """
    pending = _consume_state(runtime, str(params.get("state") or ""))  # 先消费 state
    if pending["owner_id"] != str(owner_id) or pending["session"] != _session_digest(session_token):
        raise TripError(403, "OAUTH_STATE")  # 跨用户或跨会话拒绝
    if params.get("iss") and params.get("iss") != pending["issuer"]:
        raise TripError(400, "OAUTH_ISSUER")  # 回调签发方不一致
    if params.get("error"):
        log.info("oauth callback denied")  # 用户拒绝或平台拒绝
        return {"status": "not_connected", "warnings": ["AUTH_DENIED"], "provider": "tuniu"}  # 不保留已连接
    code = str(params.get("code") or "")  # 授权码
    if not code:
        raise TripError(400, "OAUTH_STATE")  # 缺少授权码
    meta = discover_issuer(runtime, pending["resource_name"])  # 换票端点
    client = ensure_client(runtime, pending["resource_name"])  # 使用同一客户端
    if client["client_id"] != pending["client_id"] or runtime.tuniu_redirect != pending["redirect_uri"]:
        raise TripError(400, "OAUTH_STATE")  # 客户端或回调已变化
    tokens = _token_request(runtime, meta, client, {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": pending["redirect_uri"],
        "code_verifier": pending["verifier"],
        "resource": pending["resource"],
    })  # 授权码加 PKCE
    connection_id = uuid.uuid4()  # 新连接编号
    save_tokens(runtime, owner_id, pending["resource"], pending["issuer"], str(tokens.get("scope") or SCOPES), tokens, connection_id)  # 加密保存
    log.info("oauth callback connected resource=%s", pending["resource_name"])  # 不写令牌
    return {
        "status": "connected",
        "provider": "tuniu",
        "resource": pending["resource_name"],
        "connection_id": str(connection_id),
    }  # 前端只看到连接结果


def refresh_tokens(runtime, owner_id: uuid.UUID, resource_name: str) -> dict:
    """作用：在到期前或被拒绝后刷新令牌。并发刷新只走一次。
    输入：runtime、owner_id、resource_name。
    输出：新的令牌包。不能刷新时抛出 AUTH_REQUIRED。
    """
    resource = resource_url(resource_name)  # 资源地址
    current = load_tokens(runtime, owner_id, resource)  # 现有令牌
    if current is None:
        raise TripError(401, "AUTH_REQUIRED")  # 未连接
    if not current.get("refresh_token"):
        raise TripError(401, "AUTH_REQUIRED")  # 没有刷新令牌只能重新授权
    lock = f"tm:v5:{runtime.environment}:oauth:refresh:{owner_id}:{resource_name}"  # 按用户和资源加锁
    locked = False  # 是否持锁
    if redis_ready(runtime.redis):
        locked = bool(runtime.redis.set(lock, "1", nx=True, ex=15))  # 避免并发刷新
        if not locked:
            latest = load_tokens(runtime, owner_id, resource)  # 等别人刷新完再读
            if latest is not None:
                return latest  # 复用新令牌
            raise TripError(401, "AUTH_REQUIRED")
    try:
        meta = discover_issuer(runtime, resource_name)  # 令牌端点
        client = ensure_client(runtime, resource_name)  # 同一客户端
        fresh = _token_request(runtime, meta, client, {
            "grant_type": "refresh_token",
            "refresh_token": current["refresh_token"],
            "resource": resource,
        })  # 刷新
        if not fresh.get("refresh_token"):
            fresh["refresh_token"] = current["refresh_token"]  # 平台未轮换时保留旧刷新令牌
        save_tokens(
            runtime,
            owner_id,
            resource,
            meta["issuer"],
            str(fresh.get("scope") or current.get("scope") or SCOPES),
            fresh,
            uuid.UUID(current["connection_id"]),
        )  # 原子替换整包
        return fresh  # 返回新令牌给本次查询
    except TripError:
        raise TripError(401, "AUTH_REQUIRED")  # 刷新被拒绝就要求重新授权
    finally:
        if locked and redis_ready(runtime.redis):
            runtime.redis.delete(lock)  # 释放刷新锁


def access_token(runtime, owner_id: uuid.UUID, resource_name: str) -> str:
    """作用：取出仍可用的访问令牌，必要时先刷新。
    输入：runtime、owner_id、resource_name。
    输出：访问令牌。未连接时抛出 AUTH_REQUIRED。
    """
    resource = resource_url(resource_name)  # 资源
    current = load_tokens(runtime, owner_id, resource)  # 本地令牌
    if current is None:
        raise TripError(401, "AUTH_REQUIRED")  # 未授权
    expires = current.get("expires_at")  # 到期时间
    if expires and datetime.fromisoformat(expires) <= datetime.now(timezone.utc) + timedelta(seconds=60):
        current = refresh_tokens(runtime, owner_id, resource_name)  # 即将到期先刷新
    token = current.get("access_token")  # 访问令牌
    if not token:
        raise TripError(401, "AUTH_REQUIRED")  # 密文里没有可用令牌
    return token  # 只给 MCP 调用使用


def disconnect(runtime, owner_id: uuid.UUID, connection_id: uuid.UUID) -> dict:
    """作用：断开当前用户的一条途牛连接。火车和酒店互不影响。
    输入：runtime、owner_id、connection_id。
    输出：撤销结果。
    """
    current = None  # 先找出对应令牌以便尝试远端撤销
    name = ""  # 火车或酒店别名
    from app.oauth.store import list_connections  # 列出连接不含令牌

    for item in list_connections(runtime, owner_id):
        if item["id"] == str(connection_id) and item.get("resource"):
            name = "train" if str(item["resource"]).endswith("/train") else "hotel"  # 还原资源别名
            current = load_tokens(runtime, owner_id, item["resource"])  # 本地冻结前取出令牌
            break
    frozen = revoke_local(runtime, owner_id, connection_id)  # 先让本地立即不可用
    if frozen is None:
        raise TripError(404, "NOT_FOUND")  # 不存在
    if current and current.get("access_token") and name and tuniu_enabled(runtime):
        try:
            meta = discover_issuer(runtime, name)  # 撤销端点
            client = ensure_client(runtime, name)  # 同一客户端
            request(
                runtime,
                "POST",
                meta["revocation_endpoint"],
                data={"token": current["access_token"], "client_id": client["client_id"]},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )  # 远端失败不影响本地已断开
        except Exception:
            log.info("oauth revoke remote failed")  # 只记类别
    return frozen  # 本地已撤销
