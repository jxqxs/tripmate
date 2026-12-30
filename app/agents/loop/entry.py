"""R7 单独测试入口。默认关闭，不接入生产 /turns。"""
from __future__ import annotations

from app.agents.loop.core import Scope, Session, run_turn
from app.agents.loop.port import ProjectPort
from app.agents.loop.transport import loop_enabled


def open_session(runtime, owner_id, trip_id, thread_id: str) -> tuple[Session, ProjectPort, Scope]:
    if not loop_enabled():
        raise RuntimeError("LOOP_DISABLED")
    scope = Scope(str(owner_id), str(trip_id), str(thread_id))
    return Session(scope), ProjectPort(runtime, owner_id, trip_id, str(thread_id)), scope


def run_loop_turn(session: Session, port: ProjectPort, scope: Scope, text: str, model) -> dict:
    if not loop_enabled():
        raise RuntimeError("LOOP_DISABLED")
    return run_turn(session, scope, text, model, port, max_steps=6)
