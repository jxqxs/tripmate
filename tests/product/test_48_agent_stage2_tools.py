"""R15 统一 Agent 阶段二工具链验收（隔离 fixture，不调用真实模型）。

覆盖阶段二迁移到统一工具的全部业务：
- 行程变更预览提案（preview_itinerary_change）与确认/拒绝，确认前正式计划不变；
- 天气、地点、步行路线（高德只读）通过工具调用并回传模型；
- 已确认记忆、用户偏好、旅行记录（search_memories / get_user_preferences / get_trip_records）；
- 手账展示层预览、加入手账卡片预览与确认，模型不直接写库；
- 统一开关开启后旧模型路由与 build_utterance 不再活跃；关闭开关仍可回滚旧路由。
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from PIL import Image

from app.agents.agent.model import ScriptedAgentModel, final_message, tool_call, tool_calls
from app.ai.transport import FixtureTransport
from app.main import create_app
from app.services.accounts import provision_user
from app.services.trips import bind_user
from sqlalchemy import text

ZONE = ZoneInfo("Asia/Shanghai")
FROZEN = datetime(2026, 12, 18, 10, 0, tzinfo=ZONE)


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["TM_STAGE"] = "M10"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _app(transport=None):
    app = create_app(env=_env(), use_dotenv=False, transport=transport or FixtureTransport())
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


def _turn(client: TestClient, csrf: str, value: str, *, trip_id=None, thread_id=None, direct_action=None):
    body = {"text": value, "persona": "gentle"}
    if trip_id:
        body["trip_id"] = trip_id
    if thread_id:
        body["thread_id"] = thread_id
    if direct_action is not None:
        body["direct_action"] = direct_action
    return client.post("/api/v1/turns", headers=_headers(csrf), json=body)


def _trip(client: TestClient, csrf: str, title: str = "青禾两日") -> str:
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": title})
    assert created.status_code in {200, 201}, created.text
    return created.json()["trip_id"]


def _sample_plan_trip(client: TestClient, csrf: str) -> str:
    trip_id = _trip(client, csrf)
    seeded = client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"sample": "qinghe"})
    assert seeded.status_code == 200, seeded.text
    return trip_id


def _tool_results(model: ScriptedAgentModel) -> list[list[dict]]:
    """返回每轮模型调用时已经收到的工具结果（验证服务端结果确实回传模型）。"""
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


def test_r15_itinerary_preview_proposal_and_confirmation(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r15p")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip_id = _sample_plan_trip(client, csrf)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_call("preview_itinerary_change", {"action": "remove", "activity_id": "old_tower"}),
                    final_message("已准备取消旧塔的待确认提案，确认前正式行程不变。"),
                    tool_call("preview_itinerary_change", {"action": "remove", "activity_id": "return_station"}),
                    final_message("返程车站已锁定，不能取消。"),
                ]
            )
            runtime.agent_model = model
            preview = _turn(client, csrf, "帮我把旧塔取消掉", trip_id=trip_id)
            assert preview.status_code == 200, preview.text
            body = preview.json()
            assert body.get("branch") == "unified_agent", body
            assert body.get("action") == "plan.propose", body
            assert body.get("needs_confirm") is True, body
            proposal = body.get("proposal") or {}
            assert proposal.get("proposal_id") and proposal.get("base_revision") == 1, proposal
            assert "待确认" in body.get("text", ""), body
            plan_before = client.get(f"/api/v1/trips/{trip_id}/plan").json()
            assert plan_before["revision"] == 1, plan_before
            assert any(item["id"] == "old_tower" for item in plan_before["plan"]["activities"]), plan_before

            # 锁定活动被服务端拒绝，不生成提案
            locked = _turn(client, csrf, "返程车站也取消吧", trip_id=trip_id, thread_id=body["thread_id"]).json()
            assert locked.get("branch") == "unified_agent", locked
            assert "proposal" not in locked, locked
            assert any(step.get("outcome") == "error" for step in locked.get("tool_trace") or []), locked.get("tool_trace")

            # 待确认提案用高确定快捷确认，不再调用模型
            calls_before = len(model.calls)
            confirmed = _turn(client, csrf, "确认", trip_id=trip_id, thread_id=body["thread_id"]).json()
            assert confirmed.get("branch") == "unified_shortcut", confirmed
            assert confirmed.get("action") == "plan.accept", confirmed
            assert len(model.calls) == calls_before, "待确认提案的确认指令不应调用模型"
            plan_after = client.get(f"/api/v1/trips/{trip_id}/plan").json()
            assert plan_after["revision"] == 2, plan_after
            assert not any(item["id"] == "old_tower" for item in plan_after["plan"]["activities"]), plan_after
            assert any(item["id"] == "return_station" and item["locked"] for item in plan_after["plan"]["activities"]), plan_after
    finally:
        _close(app)


def test_r15_weather_places_route_tools_and_missing_city_clarify(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r15w")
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
                    tool_calls(
                        ("get_weather", {"city": "青禾市", "date": "2026-12-19"}),
                        ("search_places", {"city": "青禾市", "keywords": "听雨桥"}),
                        ("get_route", {"origin_ref": "place_a", "destination_ref": "station_b"}),
                    ),
                    final_message("天气、听雨桥地点和步行路线都已按工具结果核对。"),
                    final_message("想查哪座城市的天气？直接告诉我城市名就好。"),
                ]
            )
            runtime.agent_model = model
            reply = _turn(client, csrf, "青禾市19号天气怎么样，听雨桥在哪，从听雨桥走到车站要多久", thread_id=thread_id)
            assert reply.status_code == 200, reply.text
            body = reply.json()
            assert body.get("branch") == "unified_agent", body
            assert (body.get("weather") or {}).get("items"), body
            assert body["weather"]["items"][0].get("text") == "晴", body["weather"]
            assert (body.get("places") or {}).get("items"), body
            assert body["places"]["items"][0].get("name") == "听雨桥", body["places"]
            route_items = (body.get("route") or {}).get("items") or []
            assert route_items and route_items[0].get("duration_s") == 1200, body.get("route")
            tools_used = {step.get("tool") for step in body.get("tool_trace") or [] if step.get("tool")}
            assert {"get_weather", "search_places", "get_route"} <= tools_used, body.get("tool_trace")
            results = _tool_results(model)[1]
            assert any(item.get("date") == "2026-12-19" and item.get("items") for item in results), results
            assert any(item.get("keywords") == "听雨桥" for item in results), results
            assert any(item.get("status") == "ok" and item.get("items") for item in results), results

            # 没有城市上下文时，服务端追问城市而不是编造
            runtime.agent_model = ScriptedAgentModel([tool_call("get_weather", {}), final_message("想查哪座城市？")])
            asked = _turn(client, csrf, "今天天气怎么样")
            assert asked.status_code == 200, asked.text
            asked_body = asked.json()
            assert asked_body.get("action") == "weather.ask", asked_body
            assert asked_body.get("ask") == "ask:weather", asked_body
            assert asked_body.get("branch") == "unified_agent", asked_body
    finally:
        _close(app)


def test_r15_memories_preferences_and_trip_records(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r15m")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            created = client.post(
                "/api/v1/memories",
                headers=_headers(csrf),
                json={"kind": "preference", "key": "depart_after", "value": "通常上午 10 点后出发"},
            )
            assert created.status_code == 200, created.text
            confirmed = client.post(f"/api/v1/memories/{created.json()['id']}/confirm", headers=_headers(csrf))
            assert confirmed.status_code == 200, confirmed.text
            trip_id = _trip(client, csrf)
            event = client.post(
                f"/api/v1/trips/{trip_id}/events",
                headers=_headers(csrf),
                json={"place_id": "place_a", "kind": "visited", "note": "桥边风很软"},
            )
            assert event.status_code == 200, event.text
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_calls(
                        ("search_memories", {"query": "我通常几点出发"}),
                        ("get_user_preferences", {}),
                        ("get_trip_records", {}),
                    ),
                    final_message("已核对你的出发偏好和这趟的旅行记录。"),
                ]
            )
            runtime.agent_model = model
            reply = _turn(client, csrf, "我通常几点出发，顺便看看我的偏好和这趟记录", trip_id=trip_id)
            assert reply.status_code == 200, reply.text
            body = reply.json()
            assert body.get("branch") == "unified_agent", body
            tools_used = {step.get("tool") for step in body.get("tool_trace") or [] if step.get("tool")}
            assert {"search_memories", "get_user_preferences", "get_trip_records"} <= tools_used, body.get("tool_trace")
            results = _tool_results(model)[1]
            assert len(results) == 3, results
            assert any("10 点后" in json.dumps(item, ensure_ascii=False) for item in results), results
            prefs = next(item for item in results if any(isinstance(row, dict) and row.get("key") == "depart_after" for row in item.get("items") or []))
            assert prefs["items"][0].get("scope") == "long_term", prefs
            records = next(item for item in results if any(isinstance(row, dict) and row.get("kind") == "visit" for row in item.get("items") or []))
            assert "桥边风很软" in json.dumps(records, ensure_ascii=False), records
    finally:
        _close(app)


def test_r15_journal_preview_patch_and_confirm_applies(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r15j")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip_id = _trip(client, csrf, "苏州河一日")
            made = client.post(
                f"/api/v1/trips/{trip_id}/journal/book",
                headers=_headers(csrf),
                json={"text": "苏州河很美。桥边风也软。给这趟旅行做本手账", "may_generate": True},
            )
            assert made.status_code == 200, made.text
            journal_id = made.json()["journal_id"]
            revision_before = made.json()["revision"]
            original_before = made.json()["book"]["pages"][0]["compose"]["sections"][0]["originalText"]
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_call("preview_journal_change", {"action": "preview", "text": "把第一页写短一点"}),
                    final_message("这是手账展示层预览，确认前正文不会改。"),
                ]
            )
            runtime.agent_model = model
            preview = _turn(client, csrf, "把第一页手账写短一点", trip_id=trip_id)
            assert preview.status_code == 200, preview.text
            body = preview.json()
            assert body.get("branch") == "unified_agent", body
            assert body.get("action") == "journal.patch", body
            assert body.get("needs_confirm") is True, body
            assert (body.get("journal") or {}).get("journal_id") == journal_id, body
            unchanged = client.get(f"/api/v1/journals/{journal_id}").json()
            assert unchanged["revision"] == revision_before, "预览阶段不能写入手账"
            calls_before = len(model.calls)
            confirmed = _turn(client, csrf, "确认", trip_id=trip_id, thread_id=body["thread_id"]).json()
            assert confirmed.get("branch") == "unified_shortcut", confirmed
            assert confirmed.get("action") == "journal.apply", confirmed
            assert len(model.calls) == calls_before, "手账预览确认不应调用模型"
            applied = client.get(f"/api/v1/journals/{journal_id}").json()
            assert applied["revision"] == revision_before + 1, applied
            assert applied["book"]["pages"][0]["compose"]["sections"][0]["originalText"] == original_before, applied
    finally:
        _close(app)


def test_r15_journal_include_card_preview_and_confirm(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r15c")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip_id = _trip(client, csrf, "青禾街角")
            suggested = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={
                    "mode": "game",
                    "trigger": "user_request",
                    "trip_id": trip_id,
                    "context": {"scene": "street", "remaining_min": 30, "travel_min": 0, "energy": "high", "evidence": {"place_confirmed": True}},
                },
            )
            assert suggested.status_code == 200, suggested.text
            quest_id = suggested.json()["quest_id"]
            for action in ("accept", "complete"):
                moved = client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": action})
                assert moved.status_code == 200, moved.text
            noted = client.post(
                f"/api/v1/quests/{quest_id}/materials",
                headers=_headers(csrf),
                json={"text": "巷口的窗还亮着。", "join_journal": False, "keep_note": True},
            )
            assert noted.status_code == 200, noted.text
            assert client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"] == []

            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_call("preview_journal_change", {"action": "include", "source_ids": ["not-a-uuid"]}),
                    final_message("没找到那条记录，手账没有变化。"),
                    tool_call("preview_journal_change", {"action": "include", "source_ids": [quest_id]}),
                    final_message("已生成待确认手账卡，确认前不会写入。"),
                ]
            )
            runtime.agent_model = model
            forged = _turn(client, csrf, "把不存在的那条加入手账", trip_id=trip_id).json()
            assert forged.get("branch") == "unified_agent", forged
            assert "journal_card" not in forged, forged
            assert any(step.get("outcome") == "error" for step in forged.get("tool_trace") or []), forged.get("tool_trace")
            assert client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"] == []

            preview = _turn(client, csrf, "把巷口那条记录加入手账", trip_id=trip_id).json()
            assert preview.get("branch") == "unified_agent", preview
            assert preview.get("action") == "journal.preview", preview
            assert preview.get("needs_confirm") is True, preview
            card = preview.get("journal_card") or {}
            assert card.get("status") == "pending" and card.get("card_id"), preview
            assert [item.get("source") for item in card.get("sources") or []] == [quest_id], card
            assert client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"] == [], "确认前不能授权素材"

            calls_before = len(model.calls)
            confirmed = _turn(client, csrf, "确认", trip_id=trip_id, thread_id=preview["thread_id"]).json()
            assert confirmed.get("branch") == "unified_shortcut", confirmed
            assert confirmed.get("action") == "journal.accept", confirmed
            assert len(model.calls) == calls_before, "手账卡确认不应调用模型"
            assert confirmed.get("journal", {}).get("journal_id"), confirmed
            moments = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
            assert any("窗还亮着" in str(item.get("quote") or "") for item in moments), moments
    finally:
        _close(app)


def _fake_train_lookup(runtime, owner_id, payload, idem_key):
    assert payload.get("operation") == "train", payload
    return {
        "status": "ok",
        "query_scope": dict(payload.get("params") or {}),
        "items": [
            {
                "train_no": "G41",
                "from_station": "青禾站",
                "to_station": "杭州站",
                "depart_at": "08:00",
                "arrive_at": "09:10",
                "lowest_price_fen": 12000,
                "price_scope": "list_lowest",
                "seat_stock": None,
            }
        ],
        "warnings": ["fixture_data"],
        "observed_at": "2026-12-18T10:00:00+08:00",
        "valid_until": "2026-12-18T12:00:00+08:00",
        "source_ref": "fake://train",
    }


def test_r15_unified_mode_disables_legacy_model_route_and_build_utterance(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r15l")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            first = _turn(client, csrf, "我想去杭州玩两天，12月19日出发，2个人，预算2000元")
            assert first.status_code == 200, first.text
            thread_id = first.json()["thread_id"]
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            monkeypatch.setenv("TM_LLM_ROUTER", "1")
            runtime = app.state.runtime
            runtime.agent_model = ScriptedAgentModel([None])  # 统一模型不可用，走受限异常降级
            with patch("app.tools.gateway.lookup", side_effect=_fake_train_lookup), patch(
                "app.services.llm_router.model_route", side_effect=AssertionError("统一模式下旧模型路由不得活跃")
            ), patch("app.services.llm_router.build_utterance", side_effect=AssertionError("统一模式下不得再转写中文句子")):
                degraded = _turn(client, csrf, "从青禾市出发的火车票", thread_id=thread_id)
            assert degraded.status_code == 200, degraded.text
            body = degraded.json()
            assert body.get("branch") != "unified_agent", body
            assert body.get("action") == "train.query", body
            assert body.get("train", {}).get("items"), body

            # 关闭开关后回到旧路由，仍能完成业务查询
            monkeypatch.delenv("TM_AGENT_TOOL_LOOP", raising=False)
            monkeypatch.delenv("TM_LLM_ROUTER", raising=False)
            runtime.agent_model = None
            with patch("app.tools.gateway.lookup", side_effect=_fake_train_lookup):
                rolled_back = _turn(client, csrf, "从青禾市出发的火车票", thread_id=thread_id)
            assert rolled_back.status_code == 200, rolled_back.text
            assert rolled_back.json().get("train", {}).get("items") or rolled_back.json().get("action") == "train.query"
    finally:
        _close(app)


def test_r15_journal_material_preview_and_write_confirm(monkeypatch):
    """手账素材预览必须进入待确认状态；回复“写入手账”直接成书且不调用模型。"""
    app = _app()
    username, password = _new_user(app, "r15m")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip_id = _trip(client, csrf, "樱花大道手账")
            recorded = client.post(
                f"/api/v1/trips/{trip_id}/journal/moments",
                headers=_headers(csrf),
                json={"text": "这是我拍的樱花大道", "source": "manual", "keep_whole": True},
            )
            assert recorded.status_code in {200, 201}, recorded.text
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_call("preview_journal_change", {"action": "generate", "text": "给这趟旅行做本手账"}),
                    final_message("已生成手账素材预览，确认前还没有生成正式手账。"),
                ]
            )
            runtime.agent_model = model
            preview = _turn(client, csrf, "给这趟旅行做本手账", trip_id=trip_id).json()
            assert preview.get("branch") == "unified_agent", preview
            assert preview.get("action") == "journal.preview", preview
            assert (preview.get("journal") or {}).get("moments"), preview
            cards = client.get(f"/api/v1/trips/{trip_id}/pending-cards").json()
            assert (cards.get("journal_preview") or {}).get("moments"), cards

            calls_before = len(model.calls)
            written = _turn(client, csrf, "写入手账", trip_id=trip_id, thread_id=preview["thread_id"]).json()
            assert written.get("branch") == "unified_shortcut", written
            assert written.get("action") == "journal.generate", written
            assert len(model.calls) == calls_before, "手账写入手账确认不应调用模型"
            assert (written.get("journal") or {}).get("book"), written
            after = client.get(f"/api/v1/trips/{trip_id}/pending-cards").json()
            assert not after.get("journal_preview"), after
    finally:
        _close(app)


def _jpeg_bytes() -> bytes:
    from io import BytesIO

    image = Image.new("RGB", (64, 48), (120, 170, 210))
    out = BytesIO()
    image.save(out, format="JPEG", quality=90)
    return out.getvalue()


def test_r14_chat_photo_uploaded_described_and_auto_bound(monkeypatch):
    """对话发图：上传素材库、看图写说明、记为手账素材，并在生成手账时自动配图。"""
    app = _app()
    username, password = _new_user(app, "r14p")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip_id = _trip(client, csrf, "樱花大道手账")
            opened = client.patch("/api/v1/media/consents", headers=_headers(csrf), json={"cloud_image": True})
            assert opened.status_code == 200, opened.text
            uploaded = client.post(
                "/api/v1/media",
                headers=_headers(csrf),
                data={"trip_id": trip_id},
                files=[("files", ("sakura.jpg", _jpeg_bytes(), "image/jpeg"))],
            )
            assert uploaded.status_code == 200, uploaded.text
            item = uploaded.json()["items"][0]
            assert item.get("status") == "ok", uploaded.text
            media_id = item["media_id"]

            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel([final_message("收到这张照片了。")])
            runtime.agent_model = model
            turn = _turn_with_media(client, csrf, "这是我拍的樱花大道", trip_id, [media_id])
            assert turn.status_code == 200, turn.text
            body = turn.json()
            assert body.get("branch") == "unified_agent", body
            assert "已收到照片并记入手账素材" in body.get("text", ""), body
            assert (body.get("photos") or [{}])[0].get("media_id") == media_id, body
            moments = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
            photo_moments = [row for row in moments if row.get("source") == "photo"]
            assert photo_moments, moments
            assert photo_moments[0].get("source_ref") == media_id, photo_moments
            assert "水面" in str(photo_moments[0].get("quote") or ""), photo_moments

            generated = client.post(
                f"/api/v1/trips/{trip_id}/journal/book",
                headers=_headers(csrf),
                json={"text": "给这趟旅行做本手账", "may_generate": True},
            )
            assert generated.status_code == 200, generated.text
            book = generated.json()["book"]
            found = [
                pid
                for page in book["pages"]
                for section in page["compose"]["sections"]
                for pid in section.get("photoIds") or []
            ]
            assert media_id in found, found
    finally:
        _close(app)


def _turn_with_media(client: TestClient, csrf: str, value: str, trip_id: str, media_ids: list[str]):
    return client.post(
        "/api/v1/turns",
        headers=_headers(csrf),
        json={"text": value, "persona": "gentle", "trip_id": trip_id, "media_ids": media_ids},
    )

def test_r16_add_photo_and_shortened_copy_to_existing_journal(monkeypatch):
    """发图后要求把图片和缩短文案加入现有手账：应追加页面到原手账并绑定照片，不能只口头说已加入。"""
    app = _app()
    username, password = _new_user(app, "r16j")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip_id = _trip(client, csrf, "五亭桥手账")
            recorded = client.post(
                f"/api/v1/trips/{trip_id}/journal/moments",
                headers=_headers(csrf),
                json={"text": "这是我拍的晚霞", "source": "manual", "keep_whole": True},
            )
            assert recorded.status_code in {200, 201}, recorded.text
            generated = client.post(
                f"/api/v1/trips/{trip_id}/journal/book",
                headers=_headers(csrf),
                json={"text": "先做本手账", "may_generate": True},
            )
            assert generated.status_code == 200, generated.text
            old = generated.json()
            old_id = old["journal_id"]
            old_pages = len(old["book"]["pages"])

            opened = client.patch("/api/v1/media/consents", headers=_headers(csrf), json={"cloud_image": True})
            assert opened.status_code == 200, opened.text
            uploaded = client.post(
                "/api/v1/media",
                headers=_headers(csrf),
                data={"trip_id": trip_id},
                files=[("files", ("bridge.jpg", _jpeg_bytes(), "image/jpeg"))],
            )
            assert uploaded.status_code == 200, uploaded.text
            media_id = uploaded.json()["items"][0]["media_id"]

            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel([final_message("收到照片了。")])
            runtime.agent_model = model
            turn = _turn_with_media(client, csrf, "这是五亭桥", trip_id, [media_id])
            assert turn.status_code == 200, turn.text
            thread_id = turn.json()["thread_id"]

            short = "画面中央是横跨水面的石拱桥，灰白条石砌成，倒影清晰。"
            saved = client.post(
                f"/api/v1/trips/{trip_id}/journal/moments",
                headers=_headers(csrf),
                json={"text": short, "source": "manual", "keep_whole": True},
            )
            assert saved.status_code in {200, 201}, saved.text

            calls_before = len(model.calls)
            added = _turn(client, csrf, "我是想加入手账把这个图片和文案", trip_id=trip_id, thread_id=thread_id).json()
            assert added.get("branch") == "unified_shortcut", added
            assert added.get("action") == "journal.generate", added
            assert len(model.calls) == calls_before, "加入现有手账是确定性快捷操作，不应调用模型"
            journal = added.get("journal") or {}
            assert journal.get("journal_id") == old_id, journal
            assert int(journal.get("revision") or 0) > int(old["revision"]), (journal.get("revision"), old["revision"])
            pages = (journal.get("book") or {}).get("pages") or []
            assert len(pages) == old_pages + 1, pages
            new_sections = (pages[-1].get("compose") or {}).get("sections") or []
            assert any(str(sec.get("originalText") or "") == short for sec in new_sections), new_sections
            photo_ids = [pid for sec in new_sections for pid in (sec.get("photoIds") or [])]
            assert media_id in photo_ids, (photo_ids, media_id)
            fetched = client.get(f"/api/v1/trips/{trip_id}/journal").json()
            assert fetched["journal_id"] == old_id
            assert len(fetched["book"]["pages"]) == old_pages + 1
    finally:
        _close(app)


def test_r17_journal_delete_page_and_expense_ledger(monkeypatch):
    """删除手账最后一页必须真实写入新版本；记账话术不能被误加入手账，并要写入支出与汇总。"""
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    app = _app()
    username, password = _new_user(app, "r17j")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip_id = _trip(client, csrf, "扬州记账")
            for text in ("这是我拍的晚霞", "这是我拍的湖水"):
                saved = client.post(
                    f"/api/v1/trips/{trip_id}/journal/moments",
                    headers=_headers(csrf),
                    json={"text": text, "source": "manual", "keep_whole": True},
                )
                assert saved.status_code in {200, 201}, saved.text
            generated = client.post(
                f"/api/v1/trips/{trip_id}/journal/book",
                headers=_headers(csrf),
                json={"text": "先做本手账", "may_generate": True},
            )
            assert generated.status_code == 200, generated.text
            old = generated.json()
            old_pages = len(old["book"]["pages"])
            assert old_pages >= 2, old

            deleted = _turn(client, csrf, "把现在手账的最后一页删除", trip_id=trip_id).json()
            assert deleted.get("branch") == "unified_shortcut", deleted
            assert deleted.get("action") == "journal.delete_page", deleted
            journal = deleted.get("journal") or {}
            assert int(journal.get("revision") or 0) > int(old["revision"]), (journal.get("revision"), old["revision"])
            assert len((journal.get("book") or {}).get("pages") or []) == old_pages - 1, journal
            fetched = client.get(f"/api/v1/trips/{trip_id}/journal").json()
            assert len(fetched["book"]["pages"]) == old_pages - 1, fetched

            added = _turn(client, csrf, "我花了20买了份海南鸡饭", trip_id=trip_id).json()
            assert added.get("branch") == "unified_shortcut", added
            assert added.get("action") == "expense.add", added
            assert "海南鸡饭" in str(added.get("text") or ""), added
            summary = added.get("summary") or {}
            assert summary.get("spent_fen") == 2000, summary
            assert len(summary.get("items") or []) == 1, summary
            item = (summary.get("items") or [])[0]
            assert item.get("title") == "海南鸡饭" and item.get("category") == "餐饮" and item.get("slot") is None, item
            after_expense = client.get(f"/api/v1/trips/{trip_id}/journal").json()
            assert len(after_expense["book"]["pages"]) == old_pages - 1, "记账不应追加手账页面"

            asked = _turn(client, csrf, "我花了多少钱", trip_id=trip_id).json()
            assert asked.get("branch") == "unified_shortcut", asked
            assert asked.get("action") == "expense.summary", asked
            assert "已消费 20 元" in str(asked.get("text") or ""), asked

            listed = client.get(f"/api/v1/trips/{trip_id}/expenses")
            assert listed.status_code == 200, listed.text
            body = listed.json()
            assert body["summary"]["spent_fen"] == 2000, body
            expense_id = body["items"][0]["expense_id"]
            removed = client.delete(f"/api/v1/trips/{trip_id}/expenses/{expense_id}", headers=_headers(csrf))
            assert removed.status_code == 200, removed.text
            assert removed.json()["summary"]["spent_fen"] == 0, removed.text
    finally:
        _close(app)
