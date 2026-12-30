"""共享情境快照。普通闲聊不触发工具，天气按需要补上。"""
import uuid  # 快照编号
from datetime import datetime, timedelta  # 快照有效期
from zoneinfo import ZoneInfo  # 上海时区

ZONE = ZoneInfo("Asia/Shanghai")  # 业务时间


def build_snapshot(runtime, owner_id, body: dict) -> dict:
    """作用：用本轮明确地点和已有工具结果组装最小快照。
    输入：runtime、owner_id 为用户；body 含场景、地点和可选天气。
    输出：快照字典。
    """
    clock = getattr(runtime, "clock", None)  # 测试时钟
    moment = clock() if clock is not None else datetime.now(ZONE)  # 组装时刻
    weather = body.get("weather")  # 调用方已经查到的天气，可空
    return {
        "snapshot_id": "ctx_" + uuid.uuid4().hex[:8],  # 本次快照编号
        "as_of": moment.isoformat(),  # 组装时间，不是上游更新时间
        "trip_id": body.get("trip_id"),  # 可以没有行程
        "plan_revision": body.get("plan_revision"),  # 没有计划时为空
        "scene": body.get("scene") or "unknown",  # 例如 cafe
        "place_confidence": body.get("place_confidence") or "user_confirmed",  # 地点来自用户确认
        "time_available_min": body.get("time_available_min"),  # 可用分钟
        "presence": body.get("presence") or "current",  # 当前位置和曾经到访分开
        "signals": list(body.get("signals") or []),  # 当前信号
        "weather": weather,  # 普通闲聊保持为空
        "material_counts": dict(body.get("material_counts") or {}),  # 素材计数
        "sources": list(body.get("sources") or []),  # 来源编号
        "consent_revision": body.get("consent_revision"),  # 授权版本
        "valid_until": (moment + timedelta(seconds=300)).isoformat(),  # 最多复用 300 秒
        "owner_bound": True,  # 快照只给当前账号使用
    }
