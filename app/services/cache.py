"""Redis 只保存带环境前缀的摘要键。键名不包含原始身份。"""
from redis import Redis
from redis.exceptions import RedisError


def make_redis(url: str) -> Redis:
    """作用：按地址创建 Redis 客户端，超时保持很短。
    输入：url 为 Redis 地址。
    输出：Redis 客户端。
    """
    return Redis.from_url(url, socket_connect_timeout=0.35, socket_timeout=0.5, decode_responses=True)


def redis_ready(client: Redis) -> bool:
    """作用：探测 Redis 是否能响应。
    输入：client 为 Redis 客户端。
    输出：能响应为 True，否则 False。
    """
    try:
        return bool(client.ping())
    except RedisError:
        return False
