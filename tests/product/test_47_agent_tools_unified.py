"""R14 统一 Agent 决策与工具执行架构验收（隔离 fixture，不调用真实模型）。

覆盖：
- 模型输出结构化工具调用，直接经 Pydantic 校验 -> 上下文补充 -> 服务端业务服务执行，
  不再经过 build_utterance 中文重写与正则重新解析；
- 火车、酒店、附近推荐三个优先业务的结构化工具链；
- 多意图/多工具调用、否定、转折、任务切换、追问恢复、候选选择；
- 待确认提案与确认后才写入草案；服务端拒绝伪造候选 ID；
- 快捷路径仅限高确定唯一操作，升级为结构化结果；
- 模型明确判断为普通聊天时，Overlay 不再进行关键词改写或业务写入；
- 参数校验失败、重复工具调用检测、模型不可用时受限降级。
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.agents.agent.model import ScriptedAgentModel, final_message, tool_call, tool_calls
from app.agents.agent.schemas import SCHEMAS, tool_schemas
from app.main import create_app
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


def _app():
    app = create_app(env=_env(), use_dotenv=False)
    app.state.runtime.clock = lambda: FROZEN
    return app


def _close(app) -> None:
    app.state.runtime.pool.close()
    app.state.runtime.engine.dispose()


def _login(client: TestClient, username: str, password: str) -> str:
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _owner(app, username: str) -> uuid.UUID:
    with app.state.runtime.engine.connect() as conn:
        return conn.execute(text("SELECT id FROM app.user_credentials(:username)"), {"username": username}).scalar_one()


def _new_user(app, prefix: str) -> tuple[str, str]:
    from app.services.accounts import provision_user

    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    provision_user(app.state.runtime.engine, username, password)
    return username, password


def _turn(client: TestClient, csrf: str, value: str, thread_id=None, key=None, direct_action=None):
    body = {"text": value, "persona": "gentle"}
    if thread_id:
        body["thread_id"] = thread_id
    if direct_action is not None:
        body["direct_action"] = direct_action
    return client.post(
        "/api/v1/turns",
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex},
        json=body,
    )


def _draft_thread(client: TestClient, csrf: str) -> tuple[str, str]:
    first = _turn(client, csrf, "我想去杭州玩两天，12月19日出发，2个人，预算2000元")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body.get("action") == "trip.draft", body
    return body["thread_id"], (body.get("trip_draft") or {})["draft_id"]


class _FakeGateway:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.train_items = [
            {
                "train_no": "G41",
                "from_station": "青禾站",
                "to_station": "杭州站",
                "depart_at": "08:00",
                "arrive_at": "09:10",
                "lowest_price_fen": 12000,
                "price_scope": "list_lowest",
                "seat_stock": None,
            },
            {
                "train_no": "G42",
                "from_station": "青禾站",
                "to_station": "杭州站",
                "depart_at": "10:00",
                "arrive_at": "11:10",
                "lowest_price_fen": 15000,
                "price_scope": "list_lowest",
                "seat_stock": None,
            },
        ]
        self.hotel_items = [
            {"hotel_id": "h1", "name": "青禾客栈", "nights": 1, "rooms": 1, "total_fen": 32000, "start_price_fen": 32000, "price_scope": "stay_total"},
            {"hotel_id": "h2", "name": "湖畔民宿", "nights": 1, "rooms": 1, "total_fen": 45000, "start_price_fen": 45000, "price_scope": "stay_total"},
        ]

    def __call__(self, runtime, owner_id, payload, idem_key):
        operation = str(payload.get("operation") or "")
        params = dict(payload.get("params") or {})
        self.calls.append((operation, params))
        if operation == "train":
            return {
                "status": "ok",
                "query_scope": params,
                "items": [dict(item) for item in self.train_items],
                "warnings": ["fixture_data"],
                "observed_at": "2026-12-18T10:00:00+08:00",
                "valid_until": "2026-12-18T12:00:00+08:00",
                "source_ref": "fake://train",
            }
        if operation == "hotel":
            return {
                "status": "ok",
                "query_scope": params,
                "items": [dict(item) for item in self.hotel_items],
                "warnings": ["fixture_data"],
                "observed_at": "2026-12-18T10:00:00+08:00",
                "valid_until": "2026-12-18T12:00:00+08:00",
                "source_ref": "fake://hotel",
            }
        raise AssertionError(f"unexpected operation: {operation}")


def test_r14_registry_uses_pydantic_schemas_and_priority_tools():
    names = {row["function"]["name"] for row in tool_schemas()}
    for expected in (
        "get_trip_context",
        "get_itinerary",
        "search_trains",
        "search_hotels",
        "get_weather",
        "search_places",
        "search_nearby",
        "get_route",
        "get_distance",
        "get_task_candidates",
        "select_candidate",
        "refine_search",
        "get_more_results",
        "preview_itinerary_change",
        "preview_journal_change",
        "search_memories",
        "get_user_preferences",
        "get_trip_records",
        "finish",
    ):
        assert expected in names and expected in SCHEMAS, expected
    train = next(row for row in tool_schemas(["search_trains"]) if row["function"]["name"] == "search_trains")
    params = train["function"]["parameters"]
    assert params.get("additionalProperties") is False
    assert "origin" in params.get("properties", {}) and "destination" in params.get("properties", {})


def test_r14_train_structured_tool_chain_and_confirmation(monkeypatch):
    app = _app()
    gateway = _FakeGateway()
    username, password = _new_user(app, "r14t")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, draft_id = _draft_thread(client, csrf)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_call("search_trains", {"origin": "青禾市"}),  # 目的地与日期由服务端从草案上下文补充
                    tool_call("finish", {"reply": "已查到去杭州的车次，列表只读不代订。"}),
                    tool_call("select_candidate", {"task": "train_search", "index": 1}),
                    final_message("已生成待确认提案，回复“确认”后写入草案。"),
                ]
            )
            runtime.agent_model = model
            with patch("app.tools.gateway.lookup", side_effect=gateway), patch(
                "app.services.llm_router.build_utterance", side_effect=AssertionError("不得再走中文重写")
            ):
                queried = _turn(client, csrf, "从青禾市出发的火车票", thread_id)
                assert queried.status_code == 200, queried.text
                body = queried.json()
                assert body.get("action") == "train.query", body
                assert body.get("branch") == "unified_agent", body
                assert body["train"]["to"] == "杭州", body["train"]
                assert gateway.calls and gateway.calls[0][0] == "train", gateway.calls
                assert gateway.calls[0][1].get("arrivalCityName") == "杭州", gateway.calls
                assert gateway.calls[0][1].get("departureDate") == "2026-12-19", gateway.calls
                tool_names = [step.get("tool") for step in body.get("tool_trace") or []]
                assert "search_trains" in tool_names and "finish" in tool_names, body.get("tool_trace")

                selected = _turn(client, csrf, "我选第1班", thread_id)
                assert selected.status_code == 200, selected.text
                proposal_body = selected.json()
                assert proposal_body.get("action") == "plan.propose", proposal_body
                assert proposal_body.get("proposal") and proposal_body.get("needs_confirm") is True, proposal_body
                assert "待确认" in proposal_body.get("text", ""), proposal_body
                draft = client.get(f"/api/v1/trips/drafts/{draft_id}").json()
                assert draft.get("activities") == [], draft  # 确认前不改草案

                calls_before = len(model.calls)
                confirmed = _turn(client, csrf, "确认", thread_id)
                assert confirmed.status_code == 200, confirmed.text
                result = confirmed.json()
                assert result.get("action") == "trip.draft", result
                assert result.get("branch") == "unified_shortcut", result
                assert len(model.calls) == calls_before, "高确定确认指令走结构化快捷路径，不再调用模型"
                assert "不代表已购票或已预订" in result.get("text", ""), result
            final_draft = client.get(f"/api/v1/trips/drafts/{draft_id}").json()
            activities = final_draft.get("activities") or []
            assert len(activities) == 1 and "G41" in str(activities[0].get("name")), final_draft
            assert activities[0].get("start") == "08:00" and activities[0].get("end") == "09:10", activities
            assert len([call for call in gateway.calls if call[0] == "train"]) == 1, gateway.calls
    finally:
        _close(app)


def test_r14_hotel_selection_negation_and_server_rejection(monkeypatch):
    app = _app()
    gateway = _FakeGateway()
    username, password = _new_user(app, "r14h")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, draft_id = _draft_thread(client, csrf)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            # 模型收到“不要查火车”，只选择酒店工具
            model = ScriptedAgentModel(
                [
                    tool_call("search_hotels", {"city": "杭州", "check_in": "2026-12-19", "check_out": "2026-12-20"}),
                    final_message("已查到杭州的酒店，先说不要查火车，所以我只查了酒店。"),
                    # 第一次选择使用伪造候选 ID，服务端必须拒绝
                    tool_call("select_candidate", {"task": "hotel_search", "candidate_id": "hotel:forged-id"}),
                    final_message("刚才那个选项没有找到，请重新确认要选哪一家。"),
                    tool_call("select_candidate", {"task": "hotel_search", "name": "青禾客栈"}),
                    final_message("已选中青禾客栈，回复“确认”后写入草案。"),
                ]
            )
            runtime.agent_model = model
            with patch("app.tools.gateway.lookup", side_effect=gateway):
                queried = _turn(client, csrf, "查一下杭州的酒店，另外不要查火车", thread_id)
                body = queried.json()
                assert body.get("action") in {"hotel.query", "chat"}, body
                assert "hotel" in body, body
                assert "train" not in body, body
                assert [call[0] for call in gateway.calls] == ["hotel"], gateway.calls
                hotel = body.get("hotel") or {}
                assert hotel.get("city") == "杭州", hotel
                assert len(hotel.get("items") or []) == 2, hotel
                trace = body.get("tool_trace") or []
                assert any(step.get("tool") == "search_hotels" for step in trace), trace
                assert not any(step.get("tool") == "search_trains" for step in trace), trace

                rejected = _turn(client, csrf, "我选刚才那个", thread_id)
                rejected_body = rejected.json()
                assert rejected_body.get("action") != "plan.propose", rejected_body
                assert "proposal" not in rejected_body, rejected_body
                assert any(step.get("outcome") == "needs_clarification" for step in rejected_body.get("tool_trace") or []) or "找到" in rejected_body.get("text", ""), rejected_body

                selected = _turn(client, csrf, "我选青禾客栈", thread_id)
                selected_body = selected.json()
                assert selected_body.get("action") == "plan.propose", selected_body
                assert selected_body.get("needs_confirm") is True, selected_body
            assert len([call for call in gateway.calls if call[0] == "hotel"]) == 1, "选择酒店不应重新查询"
            draft = client.get(f"/api/v1/trips/drafts/{draft_id}").json()
            assert draft.get("activities") == [], draft
            confirmed = _turn(client, csrf, "确认", thread_id).json()
            assert confirmed.get("action") == "trip.draft", confirmed
            draft = client.get(f"/api/v1/trips/drafts/{draft_id}").json()
            assert [item.get("name") for item in draft.get("activities") or []] == ["青禾客栈"], draft
    finally:
        _close(app)


def test_r14_nearby_clarification_pagination_and_task_switch(monkeypatch):
    app = _app()
    username, password = _new_user(app, "r14n")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, _draft_id = _draft_thread(client, csrf)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_call("search_nearby", {"center": "西湖"}),
                    final_message("想找西湖附近多大范围？可以说500米内或者步行10分钟以内。"),
                    tool_call("search_nearby", {"center": "西湖", "radius_m": 500}),
                    final_message("已按西湖附近约 500 米范围推荐。"),
                    # 后续“还有吗”两次由结构化快捷路径处理，不再调用模型；
                    # 第三次候选已展示完，模型判断只是普通聊天。
                    final_message("目前符合条件的推荐就这些了，没有更多了。"),
                    tool_call("refine_search", {"task": "nearby_search", "category": "美食"}),
                    final_message("已经换成美食类推荐。"),
                    tool_call("search_trains", {"origin": "青禾市", "destination": "杭州", "date": "2026-12-19"}),
                    final_message("已切换到火车查询。"),
                ]
            )
            runtime.agent_model = model
            asked = _turn(client, csrf, "推荐附近的景点", thread_id).json()
            assert asked.get("action") == "nearby.ask", asked
            assert asked.get("ask") == "ask:nearby_range", asked
            assert "范围" in asked.get("text", ""), asked
            assert asked.get("branch") == "unified_agent", asked
            trace = asked.get("tool_trace") or []
            assert any(step.get("tool") == "search_nearby" and step.get("outcome") == "needs_clarification" for step in trace), trace

            recommended = _turn(client, csrf, "西湖附近500米内", thread_id).json()
            assert recommended.get("action") == "nearby.recommend", recommended
            batch1 = recommended.get("suggestions") or []
            assert len(batch1) == 3, recommended
            query_id = (recommended.get("nearby") or {}).get("query_id")
            assert query_id, recommended
            seen = {item["name"] for item in batch1}

            model_calls_before = len(model.calls)
            more1 = _turn(client, csrf, "还有吗", thread_id).json()
            assert more1.get("action") == "nearby.more", more1
            assert more1.get("branch") == "unified_shortcut", more1
            assert len(model.calls) == model_calls_before, "高确定分页快捷路径不调用模型"
            batch2 = more1.get("suggestions") or []
            assert len(batch2) == 3 and not ({item["name"] for item in batch2} & seen), more1
            seen |= {item["name"] for item in batch2}

            more2 = _turn(client, csrf, "还有吗", thread_id).json()
            assert more2.get("action") == "nearby.more", more2
            batch3 = more2.get("suggestions") or []
            assert len(batch3) == 2 and not ({item["name"] for item in batch3} & seen), more2
            seen |= {item["name"] for item in batch3}

            exhausted = _turn(client, csrf, "还有吗", thread_id).json()
            assert exhausted.get("action") == "chat", exhausted
            assert exhausted.get("branch") == "unified_agent", exhausted
            assert "没有更多" in exhausted.get("text", ""), exhausted

            changed = _turn(client, csrf, "换成美食", thread_id).json()
            assert changed.get("action") == "nearby.recommend", changed
            new_query = (changed.get("nearby") or {}).get("query_id")
            assert new_query and new_query != query_id, changed

            switched = _turn(client, csrf, "先别找附近了，帮我查从青禾市到杭州的火车票", thread_id).json()
            assert switched.get("action") == "train.query", switched
            assert "train" in switched, switched
            assert switched["train"].get("items"), switched
            # 切换任务后，附近任务的工作记忆仍被保留
            from app.services.context_manager import ContextManager

            owner = _owner(app, username)
            ctx = ContextManager.load(runtime, owner, thread_id=thread_id)
            assert ctx.task("train_search") and ctx.task("nearby_search"), ctx.tasks
    finally:
        _close(app)


def test_r14_follow_up_restores_pending_fields_through_model(monkeypatch):
    app = _app()
    gateway = _FakeGateway()
    username, password = _new_user(app, "r14f")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, _draft_id = _draft_thread(client, csrf)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    # 模型只提取到目的地和日期，出发地缺失
                    tool_call("search_trains", {"destination": "杭州", "date": "2026-12-19"}),
                    final_message("从哪座城市出发去杭州？告诉我就好。"),
                    # 用户补充出发地后，模型只需给出新增字段，服务端从工作记忆补齐目的地和日期
                    tool_call("search_trains", {"origin": "青禾市"}),
                    final_message("补齐信息后查到了去杭州的车次。"),
                ]
            )
            runtime.agent_model = model
            with patch("app.tools.gateway.lookup", side_effect=gateway):
                asked = _turn(client, csrf, "查去杭州的火车票，12月19日出发", thread_id).json()
                assert asked.get("action") == "train.ask", asked
                assert asked.get("missing_slot") == "from", asked
                assert asked.get("branch") == "unified_agent", asked
                answered = _turn(client, csrf, "从青禾市出发", thread_id).json()
                assert answered.get("action") == "train.query", answered
                assert answered.get("branch") == "unified_agent", answered
                assert answered["train"]["to"] == "杭州" and answered["train"]["date"] == "2026-12-19", answered
                assert answered["train"].get("items"), answered
                assert gateway.calls and gateway.calls[0][1].get("departureCityName") == "青禾市", gateway.calls
            from app.services.context_manager import ContextManager

            owner = _owner(app, username)
            ctx = ContextManager.load(runtime, owner, thread_id=thread_id)
            assert ctx.pending.get("train_ask") in (None, ""), ctx.pending
    finally:
        _close(app)


def test_r14_multi_tool_calls_in_single_turn(monkeypatch):
    app = _app()
    gateway = _FakeGateway()
    username, password = _new_user(app, "r14m")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, _draft_id = _draft_thread(client, csrf)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_calls(
                        ("search_trains", {"origin": "青禾市", "destination": "杭州", "date": "2026-12-19"}),
                        ("search_hotels", {"city": "杭州", "check_in": "2026-12-19", "check_out": "2026-12-20"}),
                    ),
                    final_message("同时查到了去杭州的车次和酒店，已用两个工具分别核验。"),
                ]
            )
            runtime.agent_model = model
            with patch("app.tools.gateway.lookup", side_effect=gateway):
                reply = _turn(client, csrf, "帮我查从青禾市到杭州的火车票，同时看看杭州的酒店", thread_id)
            assert reply.status_code == 200, reply.text
            body = reply.json()
            assert body.get("branch") == "unified_agent", body
            assert "train" in body and "hotel" in body, body
            assert "train.query" in (body.get("actions") or []), body
            assert "hotel.query" in (body.get("actions") or []), body
            assert sorted(call[0] for call in gateway.calls) == ["hotel", "train"], gateway.calls
            trace = body.get("tool_trace") or []
            tools_used = {step.get("tool") for step in trace if step.get("tool")}
            assert {"search_trains", "search_hotels"} <= tools_used, trace
    finally:
        _close(app)


def test_r14_direct_action_shortcut_and_chat_does_not_trigger_overlay(monkeypatch):
    app = _app()
    gateway = _FakeGateway()
    username, password = _new_user(app, "r14c")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, draft_id = _draft_thread(client, csrf)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            model = ScriptedAgentModel(
                [
                    tool_call("search_trains", {"origin": "青禾市", "destination": "杭州", "date": "2026-12-19"}),
                    final_message("已查到车次。"),
                ]
            )
            runtime.agent_model = model
            with patch("app.tools.gateway.lookup", side_effect=gateway):
                queried = _turn(client, csrf, "查火车票", thread_id).json()
            assert queried.get("action") == "train.query", queried
            calls_before = len(model.calls)
            # 前端明确结构化操作：直接选择候选项，不调用模型
            direct = _turn(
                client,
                csrf,
                "选择了第一项",
                thread_id,
                direct_action={"action": "select", "target": {"task": "train_search"}, "params": {"index": 1}},
            ).json()
            assert direct.get("action") == "plan.propose", direct
            assert direct.get("branch") == "unified_shortcut", direct
            assert len(model.calls) == calls_before, "前端结构化操作不得再调用模型"

            # 模型明确判断为普通聊天：不能触发旧 Overlay 的建行程/关键词业务写入
            runtime.agent_model = ScriptedAgentModel([final_message("听起来不错，我们可以先随便聊聊。")])
            chat = _turn(client, csrf, "我想去杭州玩两天，12月19日出发，先只是随便聊聊")
            assert chat.status_code == 200, chat.text
            chat_body = chat.json()
            assert chat_body.get("action") in {"chat", "reply"}, chat_body
            assert chat_body.get("branch") == "unified_agent", chat_body
            assert chat_body.get("text") == "听起来不错，我们可以先随便聊聊。", chat_body
            assert "trip_draft" not in chat_body, chat_body
            from app.services.trip_drafts import read_pending_draft

            owner = _owner(app, username)
            assert read_pending_draft(runtime, owner, chat_body["thread_id"]) is None
    finally:
        _close(app)


def test_r14_invalid_arguments_duplicate_calls_and_fallback(monkeypatch):
    app = _app()
    gateway = _FakeGateway()
    username, password = _new_user(app, "r14v")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, _draft_id = _draft_thread(client, csrf)
            monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
            runtime = app.state.runtime
            runtime.agent_model = ScriptedAgentModel(
                [
                    tool_call("search_trains", {"origin": "青禾市", "unexpected": "x"}),
                    final_message("参数不合法，没有查询。"),
                    tool_call("search_trains", {"origin": "青禾市", "destination": "杭州", "date": "2026-12-19"}),
                    tool_call("search_trains", {"origin": "青禾市", "destination": "杭州", "date": "2026-12-19"}),
                    final_message("已查询一次，重复调用被拒绝。"),
                ]
            )
            with patch("app.tools.gateway.lookup", side_effect=gateway):
                invalid = _turn(client, csrf, "查火车", thread_id).json()
                assert invalid.get("action") == "chat", invalid
                assert any(step.get("outcome") == "INVALID_ARGUMENTS" for step in invalid.get("tool_trace") or []), invalid
                assert not gateway.calls, gateway.calls

                twice = _turn(client, csrf, "再查一次火车", thread_id).json()
                assert twice.get("action") == "train.query", twice
                assert len([call for call in gateway.calls if call[0] == "train"]) == 1, "重复工具调用只执行一次"
                assert any(step.get("outcome") == "REPEATED_ACTION" for step in twice.get("tool_trace") or []), twice

            # 模型不可用：受限异常降级回旧路由，不丢业务能力
            runtime.agent_model = ScriptedAgentModel([None])
            with patch("app.tools.gateway.lookup", side_effect=gateway):
                degraded = _turn(client, csrf, "从青禾市出发的火车票", thread_id).json()
            assert degraded.get("action") == "train.query", degraded
            assert degraded.get("branch") != "unified_agent", degraded
    finally:
        _close(app)
