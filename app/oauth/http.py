"""途牛 OAuth 与 MCP 的出站请求。fixture 不出网，live 只访问锁定主机。"""
import logging  # 只记阶段、状态和错误类别
from urllib.parse import urlsplit  # 校验主机，不记录完整地址

import httpx  # 同步请求，超时固定

from app.core.net import transmit  # 发请求前检查档位和白名单
from app.services.trips import TripError  # 发现失败时返回脱敏错误

log = logging.getLogger("tripmate.oauth")  # OAuth 专用日志，不写令牌
ALLOWED_HOST = "openapi.tuniu.cn"  # 发现、注册、令牌和 MCP 都只走这个主机
TIMEOUT_S = 8.0  # 与供应商请求时限一致


class OAuthHttpError(TripError):
    """途牛 HTTP 失败。只带类别，不带响应正文。"""


def assert_tuniu_url(url: str) -> None:
    """作用：确认地址是途牛锁定主机上的 HTTPS。
    输入：url 为待请求地址。
    输出：无。不合格时抛出 DISCOVERY_HOST。
    """
    parts = urlsplit(url)  # 拆出协议和主机
    if parts.scheme != "https" or parts.hostname != ALLOWED_HOST or parts.username or parts.password:
        raise TripError(503, "DISCOVERY_HOST")  # 拒绝任意来源的元数据地址


def request(runtime, method: str, url: str, **kwargs) -> httpx.Response:
    """作用：向途牛发出一次受控请求。测试可注入假传输。
    输入：runtime 含档位和可选假传输；method、url 为请求；kwargs 为 httpx 参数。
    输出：HTTP 响应。失败时抛出脱敏错误。
    """
    assert_tuniu_url(url)  # 先拦主机
    fake = getattr(runtime, "tuniu_http", None)  # 测试注入的模拟服务
    if fake is not None:
        return fake(method, url, **kwargs)  # 模拟测试不出网
    if runtime.profile != "live":
        raise TripError(503, "OFFLINE")  # fixture 不注册、不登录、不查询
    transmit(url, runtime.profile)  # live 才计入外部请求
    try:
        response = httpx.request(
            method,  # GET 或 POST
            url,  # 已校验的途牛地址
            timeout=TIMEOUT_S,  # 超时即停
            follow_redirects=False,  # 不跟随任意跳转
            **kwargs,  # 头和正文由调用方提供
        )
    except httpx.TimeoutException as exc:
        log.info("oauth http timeout method=%s", method)  # 不写地址和正文
        raise TripError(503, "UPSTREAM_TIMEOUT", True) from exc
    except httpx.HTTPError as exc:
        log.info("oauth http error method=%s", method)  # 网络失败只记类别
        raise TripError(503, "BAD_RESPONSE") from exc
    log.info("oauth http method=%s status=%s", method, response.status_code)  # 只记状态码
    return response  # 调用方再检查业务字段
