"""R16 统一 Agent 阶段三验收：Overlay 业务改造为工具适配器（隔离 fixture）。

覆盖：
- manage_trip_draft 工具完成对话新建草案、缺字段追问与确认创建，不经过旧 Overlay；
- journal_action 工具复用既有手账/记录业务执行层，不触发交通/住宿/地图/行程关键词接管；
- 模型明确判断普通聊天时，旧 Overlay 不再运行关键词业务写入。
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.agents.agent.model import ScriptedAgentModel, final_message, tool_call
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


def test_r16_manage_trip_draft_tool_creates_draft_and_confirms_without_overlay(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r16d")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_call(
                        "manage_trip_draft",
                        {
                            "city": "杭州",
                            "dates": ["2026-12-19", "2026-12-20"],
                            "days": 2,
                            "party_size": 2,
                            "budget_yuan": 2000,
                            "activities": ["西湖"],
                        },
                    ),
                    final_message("草案已生成，确认前不会创建正式行程。"),
                    tool_call("manage_trip_draft", {"action": "confirm"}),
                    final_message("行程已创建。"),
                ]
            )
            runtime.agent_model = model
            with patch("app.agents.companion.service._empty_overlay", side_effect=AssertionError("统一路径不得运行旧 Overlay")), patch(
                "app.agents.companion.service._journal_overlay", side_effect=AssertionError("统一路径不得运行旧 Overlay")
            ):
                drafted = _turn(client, csrf, "帮我安排一下杭州的两天旅行")
                assert drafted.status_code == 200, drafted.text
                body = drafted.json()
                assert body.get("branch") == "unified_agent", body
                assert body.get("action") == "trip.draft", body
                assert body.get("needs_confirm") is True, body
                draft = body.get("trip_draft") or {}
                assert draft.get("draft_id"), body
                assert draft.get("city") == "杭州" and draft.get("days") == 2, draft
                assert draft.get("party_size") == 2 and draft.get("budget_fen") == 200000, draft
                assert [item.get("name") for item in draft.get("activities") or []] == ["西湖"], draft
                stored = client.get(f"/api/v1/trips/drafts/{draft['draft_id']}").json()
                assert stored.get("city") == "杭州", stored
                trips_before = client.get("/api/v1/trips").json().get("items") or []
                assert len(trips_before) == 0, "确认前不能创建正式行程"

                confirmed = _turn(client, csrf, "确认", thread_id=body["thread_id"])
                assert confirmed.status_code == 200, confirmed.text
                result = confirmed.json()
                assert result.get("branch") == "unified_agent", result
                assert result.get("action") == "trip.confirm", result
                assert result.get("trip_id"), result
                created_plan = client.get(f"/api/v1/trips/{result['trip_id']}/plan")
                assert created_plan.status_code == 200, created_plan.text
                assert (created_plan.json().get("plan") or {}).get("city") == "杭州", created_plan.text
    finally:
        _close(app)


def test_r16_journal_action_tool_reuses_business_layer_without_keyword_side_effects(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r16j")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip_id = _trip(client, csrf)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_call("journal_action", {"action": "record", "text": "帮我记下：窗边有一盆薄荷，风很轻。"}),
                    final_message("记下了，这句已经进入旅行记录。"),
                ]
            )
            runtime.agent_model = model
            with patch("app.services.train_chat.handle_train_chat", side_effect=AssertionError("手账工具不得触发交通关键词接管")), patch(
                "app.services.hotel_chat.handle_hotel_chat", side_effect=AssertionError("手账工具不得触发住宿关键词接管")
            ), patch("app.services.amap_chat.handle_amap_chat", side_effect=AssertionError("手账工具不得触发地图关键词接管")), patch(
                "app.services.trip_chat.handle_trip_plan_chat", side_effect=AssertionError("手账工具不得触发改行程关键词接管")
            ):
                reply = _turn(client, csrf, "帮我记下：窗边有一盆薄荷，风很轻。", trip_id=trip_id)
            assert reply.status_code == 200, reply.text
            body = reply.json()
            assert body.get("branch") == "unified_agent", body
            assert body.get("action") == "journal.record", body
            trace = body.get("tool_trace") or []
            assert any(step.get("tool") == "journal_action" for step in trace), trace
            assert any(step.get("outcome") == "ok" for step in trace if step.get("tool") == "journal_action"), trace
            records = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json().get("items") or []
            assert any("薄荷" in str(item.get("quote") or "") for item in records), records
    finally:
        _close(app)


def test_r16_legacy_overlay_skipped_for_explicit_model_chat(monkeypatch):
    """旧路由回滚路径中，模型路由明确判定 chat 时 Overlay 也不能再关键词写入。"""
    app = _app()
    username, password = _new_user(app, "r16c")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip_id = _trip(client, csrf)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "0")
            monkeypatch.setenv("TM_LLM_ROUTER", "1")
            runtime = app.state.runtime
            runtime.profile = "live"
            runtime.agent_model = None
            decision = {"tool": "chat", "args": {}, "reply": "只是聊聊，先不建行程。"}
            with patch("app.services.llm_router.model_route", return_value=decision), patch(
                "app.agents.companion.service._empty_overlay", side_effect=AssertionError("模型明确 chat 时不得运行 Overlay")
            ), patch(
                "app.agents.companion.service._journal_overlay", side_effect=AssertionError("模型明确 chat 时不得运行 Overlay")
            ):
                response = _turn(client, csrf, "我想去杭州玩两天，先只是随便聊聊", trip_id=trip_id)
            assert response.status_code == 200, response.text
            body = response.json()
            assert body.get("branch") != "unified_agent", body
            assert body.get("action") in {"chat", "reply", "none"}, body
            assert "只是聊聊" in body.get("text", ""), body
            assert "trip_draft" not in body, body
    finally:
        _close(app)
