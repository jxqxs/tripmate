"""发现途牛受保护资源和授权服务器元数据。地址只来自校验后的发现结果。"""
import json  # 缓存发现结果
import logging  # 失败只记类别

from mcp.client.auth.utils import (  # 使用锁定的 MCP 1.29.0 发现地址规则
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
)
from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata  # 校验必要字段
from pydantic import ValidationError  # 元数据结构不对就放弃

from app.oauth.http import assert_tuniu_url, request  # 只访问途牛主机
from app.services.cache import redis_ready  # 发现结果可进 Redis
from app.services.trips import TripError  # 失败时返回可诊断类别

log = logging.getLogger("tripmate.oauth")  # 不写完整发现地址以外的秘密；这里只记阶段
ISSUER = "https://openapi.tuniu.cn"  # 锁定的授权服务器
RESOURCE = {
    "train": "https://openapi.tuniu.cn/hybrid/mcp/train",  # 火车资源
    "hotel": "https://openapi.tuniu.cn/hybrid/mcp/hotel",  # 酒店资源
}
CACHE_TTL_S = 300  # 元数据短时复用


def _norm(url: str) -> str:
    """作用：去掉地址末尾斜杠，便于和锁定 issuer 比较。
    输入：url 为发现结果里的地址。
    输出：规范化后的地址。
    """
    return str(url).rstrip("/")  # Pydantic 可能补上末尾斜杠


def resource_url(name: str) -> str:
    """作用：把 train 或 hotel 收成锁定的资源地址。
    输入：name 为资源别名。
    输出：HTTPS 资源地址。未知别名时抛出 422。
    """
    if name not in RESOURCE:
        raise TripError(422, "RESOURCE")  # 只允许火车和酒店
    return RESOURCE[name]  # 不接受用户自填 URL


def _cache_key(runtime, kind: str, name: str) -> str:
    """作用：拼出元数据缓存键。
    输入：runtime、kind、name 定位一份发现结果。
    输出：Redis 键。
    """
    return f"tm:v5:{runtime.environment}:oauth:{kind}:{name}"  # 环境分开


def _read_cache(runtime, kind: str, name: str) -> dict | None:
    """作用：读取仍有效的发现缓存。
    输入：runtime、kind、name。
    输出：字典。没有或 Redis 不可用时为空。
    """
    if not redis_ready(runtime.redis):
        return None  # 缓存不可用就重新发现
    raw = runtime.redis.get(_cache_key(runtime, kind, name))  # 取出上次结果
    if not raw:
        return None  # 未命中
    return json.loads(raw)  # 还原元数据


def _write_cache(runtime, kind: str, name: str, payload: dict) -> None:
    """作用：缓存不含令牌的发现结果。
    输入：runtime、kind、name、payload。
    输出：无。
    """
    if not redis_ready(runtime.redis):
        return  # 没有 Redis 就不缓存
    runtime.redis.set(_cache_key(runtime, kind, name), json.dumps(payload), ex=CACHE_TTL_S)  # 短时有效


def discover_resource(runtime, name: str) -> dict:
    """作用：读取并校验某个 MCP 资源的受保护资源元数据。
    输入：runtime 为运行期；name 为 train 或 hotel。
    输出：含 resource、authorization_servers 的字典。
    """
    cached = _read_cache(runtime, "prm", name)  # 先看缓存
    if cached is not None:
        return cached  # 复用已校验结果
    server = resource_url(name)  # 锁定资源
    last_error = "DISCOVERY_RESOURCE"  # 默认失败类别
    for url in build_protected_resource_metadata_discovery_urls(None, server):
        assert_tuniu_url(url)  # 发现地址也必须落在途牛主机
        response = request(runtime, "GET", url)  # 不跟随跳转
        if response.status_code != 200:
            last_error = "DISCOVERY_RESOURCE"  # 这一处没有文档就试下一处
            continue
        try:
            meta = ProtectedResourceMetadata.model_validate_json(response.content)  # 校验结构
        except ValidationError:
            last_error = "DISCOVERY_RESOURCE"  # 结构不对
            continue
        resource = _norm(str(meta.resource))  # 资源标识
        servers = [_norm(str(item)) for item in (meta.authorization_servers or [])]  # 授权服务器列表
        if resource != _norm(server) or ISSUER not in servers:
            raise TripError(503, "DISCOVERY_ISSUER")  # 资源或签发方对不上就停
        payload = {"resource": resource, "authorization_servers": servers}  # 只保留必要字段
        _write_cache(runtime, "prm", name, payload)  # 写入缓存
        return payload  # 发现成功
    log.info("oauth discover resource failed category=%s", last_error)  # 脱敏诊断
    raise TripError(503, last_error)  # 不伪造地址继续


def discover_issuer(runtime, name: str) -> dict:
    """作用：读取并校验授权服务器元数据。
    输入：runtime 为运行期；name 为 train 或 hotel，用来先确认资源。
    输出：含 issuer、各端点和 PKCE 能力的字典。
    """
    cached = _read_cache(runtime, "as", "issuer")  # 两个资源共用同一签发方
    if cached is not None:
        return cached  # 复用
    prm = discover_resource(runtime, name)  # 先确认资源指向的授权服务器
    issuer = _norm(prm["authorization_servers"][0])  # 取第一个可信签发方
    if issuer != ISSUER:
        raise TripError(503, "DISCOVERY_ISSUER")  # 不接受其他授权服务器
    last_error = "DISCOVERY_ISSUER"  # 默认失败类别
    for url in build_oauth_authorization_server_metadata_discovery_urls(issuer, resource_url(name)):
        assert_tuniu_url(url)  # 元数据地址必须可信
        response = request(runtime, "GET", url)  # 读取发现文档
        if response.status_code != 200:
            continue  # 试下一处候选
        try:
            meta = OAuthMetadata.model_validate_json(response.content)  # 校验 OAuth 元数据
        except ValidationError:
            last_error = "DISCOVERY_ISSUER"  # 结构不对
            continue
        if _norm(str(meta.issuer)) != ISSUER:
            raise TripError(503, "DISCOVERY_ISSUER")  # issuer 必须完全一致
        registration = str(meta.registration_endpoint or "")  # 注册地址必须来自发现结果
        if not registration:
            raise TripError(503, "DISCOVERY_REGISTER")  # 缺少 registration_endpoint 时不猜测 /register
        assert_tuniu_url(registration)  # 注册地址也要落在锁定主机
        methods = [str(item) for item in (meta.code_challenge_methods_supported or [])]  # PKCE 方法
        if "S256" not in methods:
            raise TripError(503, "DISCOVERY_PKCE")  # 不支持 S256 就不能继续
        payload = {
            "issuer": _norm(str(meta.issuer)),
            "authorization_endpoint": str(meta.authorization_endpoint),
            "token_endpoint": str(meta.token_endpoint),
            "registration_endpoint": registration,
            "revocation_endpoint": str(getattr(meta, "revocation_endpoint", "") or "https://openapi.tuniu.cn/oauth2/revoke"),
            "token_endpoint_auth_methods_supported": [str(item) for item in (meta.token_endpoint_auth_methods_supported or [])],
            "code_challenge_methods_supported": methods,
        }  # 后续授权只使用这些已校验地址
        for key in ("authorization_endpoint", "token_endpoint", "revocation_endpoint"):
            assert_tuniu_url(payload[key])  # 授权、换票、撤销地址都要可信
        _write_cache(runtime, "as", "issuer", payload)  # 缓存发现结果
        return payload  # 发现成功
    log.info("oauth discover issuer failed category=%s", last_error)  # 脱敏诊断
    raise TripError(503, last_error)  # 发现失败不继续注册
