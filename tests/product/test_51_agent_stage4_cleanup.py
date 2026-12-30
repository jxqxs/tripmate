"""R17 统一 Agent 阶段四验收：默认开关、强弱模型分配与旧入口清理（隔离 fixture）。

覆盖：
- live 档默认启用统一 Agent；fixture 档默认保留旧路由用于回归；显式 =0 可回滚；
- 纯闲聊短句分配轻量模型（配置 short 档 qwen-flash），需要工具/多意图任务分配强模型 qwen-plus；
- 默认统一路径不再调用旧 model_route / build_utterance / Overlay 关键词业务。
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.agents.agent.model import LightAgentModel, ScriptedAgentModel, final_message, resolve_agent_model, select_agent_model
from app.agents.companion.service import _unified_agent_enabled
from app.ai.transport import FixtureTransport
from app.main import create_app
from app.services.accounts import provision_user

ZONE = ZoneInfo("Asia/Shanghai")
FROZEN = datetime(2026, 12, 18, 10, 0, tzinfo=ZONE)


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["TM_STAGE"] = "M10"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _app():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    app.state.runtime.clock = lambda: FROZEN
    return app


def _close(app) -> None:
    app.state.runtime.pool.close()
    app.state.runtime.engine.dispose()


def _new_user(app, prefix: str) -> tuple[str, str]:
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    provision_user(app.state.runtime.engine, username, password)
    return username, password


def _login(client: TestClient, username: str, password: str) -> str:
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _headers(csrf: str) -> dict[str, str]:
    return {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}


def _turn(client: TestClient, csrf: str, value: str, *, trip_id=None, thread_id=None):
    body = {"text": value, "persona": "gentle"}
    if trip_id:
        body["trip_id"] = trip_id
    if thread_id:
        body["thread_id"] = thread_id
    return client.post("/api/v1/turns", headers=_headers(csrf), json=body)


def _trip(client: TestClient, csrf: str, title: str = "青禾街角") -> str:
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": title})
    assert created.status_code in {200, 201}, created.text
    return created.json()["trip_id"]


def test_r17_default_switch_live_on_fixture_compat_and_explicit_rollback(monkeypatch):
    monkeypatch.delenv("TM_AGENT_TOOL_LOOP", raising=False)
    assert _unified_agent_enabled(SimpleNamespace(profile="live")) is True
    assert _unified_agent_enabled(SimpleNamespace(profile="fixture")) is False
    assert _unified_agent_enabled(SimpleNamespace(profile="live", agent_tool_loop=False)) is False
    assert _unified_agent_enabled(SimpleNamespace(profile="fixture", agent_tool_loop=True)) is True

    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "0")
    assert _unified_agent_enabled(SimpleNamespace(profile="live")) is False
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    assert _unified_agent_enabled(SimpleNamespace(profile="fixture")) is True


def test_r17_model_allocation_light_chat_vs_strong_tool_tasks(monkeypatch):
    monkeypatch.delenv("TM_AGENT_MODEL_SIMPLE", raising=False)
    monkeypatch.delenv("TM_AGENT_MODEL_COMPLEX", raising=False)
    assert select_agent_model("你好呀", {}) == "qwen-flash"
    assert select_agent_model("今天有点累，随便聊聊", {}) == "qwen-flash"
    assert select_agent_model("帮我查从青禾市到杭州的火车票", {}) == "qwen-plus"
    assert select_agent_model("帮我记下：窗边有一盆薄荷", {}) == "qwen-plus"
    assert select_agent_model("查火车，顺便看看酒店", {}) == "qwen-plus"
    assert select_agent_model("你好", {"tasks": {"train_search": {}}}) == "qwen-plus"

    monkeypatch.setenv("TM_AGENT_MODEL_SIMPLE", "custom-light")
    monkeypatch.setenv("TM_AGENT_MODEL_COMPLEX", "custom-strong")
    assert select_agent_model("你好呀", {}) == "custom-light"
    assert select_agent_model("帮我查火车票", {}) == "custom-strong"

    monkeypatch.delenv("TM_AGENT_MODEL_SIMPLE", raising=False)
    monkeypatch.delenv("TM_AGENT_MODEL_COMPLEX", raising=False)
    runtime = SimpleNamespace(
        profile="live",
        catalog=SimpleNamespace(models={"short": "qwen-flash", "plan": "qwen-plus"}),
    )
    light = resolve_agent_model(runtime, "你好呀", {}, owner_id=uuid.uuid4())
    assert isinstance(light, LightAgentModel)
    with patch.dict(os.environ, {"TM_AGENT_LOOP_LIVE": "0"}, clear=False):
        strong = resolve_agent_model(runtime, "帮我查火车票", {}, owner_id=uuid.uuid4())
    assert strong is None, "未授权工具循环时强工具任务交回受限降级，而不是误用轻量闲聊模型"


def test_r17_live_default_unified_agent_skips_legacy_entries(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r17l")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip_id = _trip(client, csrf)
            monkeypatch.delenv("TM_AGENT_TOOL_LOOP", raising=False)
            runtime = app.state.runtime
            runtime.profile = "live"
            runtime.agent_model = ScriptedAgentModel([final_message("听起来不错，先聊聊就好。")])
            with patch("app.services.llm_router.model_route", side_effect=AssertionError("旧模型路由不得活跃")), patch(
                "app.services.llm_router.build_utterance", side_effect=AssertionError("不得再把结构化参数转写为中文")
            ), patch(
                "app.agents.companion.service._empty_overlay", side_effect=AssertionError("旧空行程 Overlay 不得活跃")
            ), patch(
                "app.agents.companion.service._journal_overlay", side_effect=AssertionError("旧手账 Overlay 不得活跃")
            ):
                response = _turn(client, csrf, "我想去杭州玩两天，先只是随便聊聊", trip_id=trip_id)
            assert response.status_code == 200, response.text
            body = response.json()
            assert body.get("branch") == "unified_agent", body
            assert body.get("action") in {"chat", "reply"}, body
            assert body.get("text") == "听起来不错，先聊聊就好。", body
            assert "trip_draft" not in body, body
    finally:
        _close(app)
