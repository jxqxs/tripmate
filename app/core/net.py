"""离线边界。fixture 不发出任何外部 HTTP，live 只允许配置里的主机。"""
from urllib.parse import urlsplit

# 与配置契约中写死的供应商主机一致。未列入的主机一律拒绝。
ALLOWED_HOSTS = frozenset({
    "maas.qianwenaiapi.com",
    "restapi.amap.com",
    "mcp.amap.com",
    "openapi.tuniu.cn",
    "api.smith.langchain.com",
})

external_requests = 0


class BoundaryError(RuntimeError):
    """只携带检查类别，不携带地址、密钥或响应。"""


def transmit(url: str, profile: str) -> None:
    """作用：在真正发请求前检查档位和主机。非法主机不增加计数。
    输入：url 为完整地址；profile 为 fixture 或 live。
    输出：无。fixture 或未知主机时抛出 BoundaryError。允许的 live 主机会把计数加一。
    """
    global external_requests
    host = urlsplit(url).hostname or ""
    if profile != "live":
        raise BoundaryError("offline boundary")
    if host not in ALLOWED_HOSTS:
        raise BoundaryError("host")
    external_requests += 1
