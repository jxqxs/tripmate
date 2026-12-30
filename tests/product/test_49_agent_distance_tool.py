"""R16 统一 Agent 距离工具验收（隔离 fixture，不调用真实模型）。

覆盖：
- get_distance 按地点名称查询两个地点之间的距离和步行耗时；
- 通过当前行程/草案上下文补全城市，用高德 POI + 步行查询完成解析；
- 支持显式地点引用，并在缺少起终点时追问而不是编造距离。
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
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


def _login(client: TestClient, username: str, password: str) -> str:
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _new_user(app, prefix: str) -> tuple[str, str]:
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    provision_user(app.state.runtime.engine, username, password)
    return username, password


def _headers(csrf: str) -> dict[str, str]:
    return {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}


def _turn(client: TestClient, csrf: str, value: str, *, thread_id=None):
    body = {"text": value, "persona": "gentle"}
    if thread_id:
        body["thread_id"] = thread_id
    return client.post("/api/v1/turns", headers=_headers(csrf), json=body)


def _tool_results(model: ScriptedAgentModel) -> list[list[dict]]:
    out = []
    for call in model.calls:
        rows = []
        for message in call["messages"]:
            if message.get("role") != "tool":
                continue
            try:
                rows.append(json.loads(str(message.get("content") or "{}")))
            except json.JSONDecodeError:
                rows.append({"raw": str(message.get("content") or "")})
        out.append(rows)
    return out


def test_r16_distance_tool_by_place_name_and_clarify(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r16d")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            first = _turn(client, csrf, "我想去青禾市玩两天，12月19日出发，2个人，预算2000元")
            assert first.status_code == 200, first.text
            thread_id = first.json()["thread_id"]
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_call("get_distance", {"origin": "听雨桥", "destination": "青禾站"}),
                    final_message("从听雨桥到青禾站距离约 1.45 公里，步行约 20 分钟。"),
                    tool_call("get_distance", {"origin": "听雨桥"}),
                    final_message("想查哪两个地点之间的距离？"),
                    tool_call("get_distance", {"origin_ref": "place_a", "destination_ref": "station_b"}),
                    final_message("两点之间距离约 1.45 公里。"),
                ]
            )
            runtime.agent_model = model
            reply = _turn(client, csrf, "从听雨桥到青禾站有多远", thread_id=thread_id)
            assert reply.status_code == 200, reply.text
            body = reply.json()
            assert body.get("branch") == "unified_agent", body
            assert body.get("action") == "distance.query", body
            distance = body.get("distance") or {}
            items = distance.get("items") or []
            assert items and items[0].get("distance_m") == 1450, distance
            assert items[0].get("duration_s") == 1200, distance
            assert "1.45 公里" in body.get("text", "") and "20 分钟" in body.get("text", ""), body
            tools_used = {step.get("tool") for step in body.get("tool_trace") or [] if step.get("tool")}
            assert "get_distance" in tools_used, body.get("tool_trace")
            results = _tool_results(model)[1]
            row = next((item for item in results if isinstance(item, dict) and item.get("distance_m") == 1450), None)
            assert row is not None and row.get("origin") == "听雨桥" and row.get("destination") == "青禾站", results

            asked = _turn(client, csrf, "查一下从听雨桥到哪里的距离", thread_id=thread_id)
            assert asked.status_code == 200, asked.text
            asked_body = asked.json()
            assert asked_body.get("action") == "distance.ask", asked_body
            assert asked_body.get("ask") == "ask:distance", asked_body

            by_ref = _turn(client, csrf, "听雨桥到车站多远", thread_id=thread_id)
            assert by_ref.status_code == 200, by_ref.text
            ref_body = by_ref.json()
            assert ref_body.get("action") == "distance.query", ref_body
            assert (ref_body.get("distance") or {}).get("items", [{}])[0].get("distance_m") == 1450, ref_body
    finally:
        _close(app)
