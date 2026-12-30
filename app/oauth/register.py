"""动态客户端注册。同一环境复用一份客户端，失败不自动重试。"""
import logging  # 注册失败只记状态
import time  # 等待并发注册完成

from app.oauth.discover import ISSUER, discover_issuer  # 注册地址来自发现结果
from app.oauth.http import request  # 受控 POST
from app.oauth.store import load_client, save_client  # 持久化 client_info
from app.services.cache import redis_ready  # 注册锁
from app.services.trips import TripError  # 拒绝注册时给出类别

log = logging.getLogger("tripmate.oauth")  # 不写注册响应正文
LOCK_TTL_S = 20  # 注册锁短时有效


def _lock_key(runtime) -> str:
    """作用：拼出当前环境的注册锁。
    输入：runtime 含环境和回调地址。
    输出：Redis 键。
    """
    return f"tm:v5:{runtime.environment}:oauth:dcr"  # 同一环境同时只注册一次


def ensure_client(runtime, resource_name: str) -> dict:
    """作用：取得可复用的客户端；没有时才向途牛注册一次。
    输入：runtime 为运行期；resource_name 为 train 或 hotel。
    输出：client_info。注册失败时抛出脱敏错误。
    """
    existing = load_client(runtime)  # 重启后优先复用
    if existing is not None:
        return existing  # 不按用户重复注册
    if not runtime.tuniu_redirect or not runtime.oauth_vault_key:
        raise TripError(503, "OAUTH_CONFIG")  # 缺回调或保管密钥就不能注册
    meta = discover_issuer(runtime, resource_name)  # 注册地址必须来自发现
    locked = False  # 是否拿到注册锁
    if redis_ready(runtime.redis):
        locked = bool(runtime.redis.set(_lock_key(runtime), "1", nx=True, ex=LOCK_TTL_S))  # 并发时只有一个去注册
        if not locked:
            for _ in range(20):
                time.sleep(0.1)  # 等待先到者写完
                existing = load_client(runtime)  # 再读库
                if existing is not None:
                    return existing  # 复用别人刚注册的客户端
            raise TripError(503, "REGISTRATION_BUSY", True)  # 仍没有结果就让调用方稍后重试
    try:
        existing = load_client(runtime)  # 拿到锁后再读一次
        if existing is not None:
            return existing  # 避免重复注册
        body = {
            "client_name": f"TripMate-{runtime.environment}",  # 区分开发环境和正式环境
            "application_type": "web",  # 服务端部署
            "redirect_uris": [runtime.tuniu_redirect],  # 与后续授权请求保持一致
            "grant_types": ["authorization_code", "refresh_token"],  # 需要刷新时声明
            "response_types": ["code"],  # 授权码流程
            "token_endpoint_auth_method": "none",  # 先按公共客户端加 PKCE 注册
            "scope": "capability:invoke offline_access",  # 调用工具并申请刷新令牌
        }  # 不把 API Key 或保管密钥当作注册凭据
        response = request(
            runtime,
            "POST",
            meta["registration_endpoint"],
            json=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )  # 注册失败不自动重试
        if response.status_code in {401, 403}:
            log.info("oauth register denied status=%s", response.status_code)  # 区分拒绝注册
            raise TripError(503, "REGISTRATION_DENIED")  # 不改用 API Key 当初始凭据
        if response.status_code not in {200, 201}:
            log.info("oauth register failed status=%s", response.status_code)  # 其他失败
            raise TripError(503, "REGISTRATION_FAILED")
        try:
            payload = response.json()  # 注册结果
        except ValueError as exc:
            raise TripError(503, "REGISTRATION_INVALID") from exc  # 不是 JSON
        client_id = str(payload.get("client_id") or "")  # 必须有客户端编号
        if not client_id:
            raise TripError(503, "REGISTRATION_INVALID")  # 无效注册信息
        auth_method = str(payload.get("token_endpoint_auth_method") or "none")  # 以平台返回为准
        info = {
            "issuer": ISSUER,
            "client_id": client_id,
            "client_secret": payload.get("client_secret"),  # 可能没有
            "auth_method": auth_method,
            "redirect_uri": runtime.tuniu_redirect,
            "expires_at": payload.get("client_secret_expires_at") or payload.get("expires_at"),
        }  # 保存后续授权需要的字段
        save_client(runtime, info)  # 加密入库
        saved = load_client(runtime)  # 若并发冲突，读回先写入的一份
        return saved or info  # 返回可复用客户端
    finally:
        if locked and redis_ready(runtime.redis):
            runtime.redis.delete(_lock_key(runtime))  # 释放注册锁
