"""循环会话状态。焦点、别名和待决卡按用户、旅行、线程保存。"""
from __future__ import annotations

import json

from app.services.cache import redis_ready

TTL = 86400


def _key(runtime, owner_id, trip_id, thread_id: str) -> str:
    return f"loop-session:{runtime.environment}:{owner_id}:{trip_id}:{thread_id}"


def load_loop(runtime, owner_id, trip_id, thread_id: str) -> dict:
    key = _key(runtime, owner_id, trip_id, str(thread_id))
    raw = None
    if redis_ready(runtime.redis):
        raw = runtime.redis.get(key)
    if raw is None:
        raw = (getattr(runtime, "loop_sessions", None) or {}).get(key)
    if not raw:
        return {}
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def save_loop(runtime, owner_id, trip_id, thread_id: str, payload: dict) -> dict:
    key = _key(runtime, owner_id, trip_id, str(thread_id))
    raw = json.dumps(payload, ensure_ascii=False)
    if getattr(runtime, "loop_sessions", None) is None:
        runtime.loop_sessions = {}
    runtime.loop_sessions[key] = raw
    if redis_ready(runtime.redis):
        runtime.redis.set(key, raw, ex=TTL)
    return payload


def latest_thread(runtime, owner_id, trip_id) -> str:
    key = f"loop-thread:{runtime.environment}:{owner_id}:{trip_id}"
    raw = None
    if redis_ready(runtime.redis):
        raw = runtime.redis.get(key)
    if raw is None:
        raw = (getattr(runtime, "loop_threads", None) or {}).get(key)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return str(raw or "")


def remember_thread(runtime, owner_id, trip_id, thread_id: str) -> None:
    key = f"loop-thread:{runtime.environment}:{owner_id}:{trip_id}"
    if getattr(runtime, "loop_threads", None) is None:
        runtime.loop_threads = {}
    runtime.loop_threads[key] = str(thread_id)
    if redis_ready(runtime.redis):
        runtime.redis.set(key, str(thread_id), ex=TTL)
