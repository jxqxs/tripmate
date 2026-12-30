"""R11：P0 凭据/业务幂等同源混用、行程版本一致性与双卡独立验收。

只使用本地隔离 fixture；模型传输、预算预占和远端依赖均替换为替身。
失败断言只保留稳定原因码，不输出参数原文、环境变量或数据库行。
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import uuid
from pathlib import Path
from copy import deepcopy
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

import app.agents.loop.bridge as bridge
import app.services.plans as plans_service
from app.agents.loop.core import Scope, Session, run_turn
from app.agents.loop.port import ProjectPort
from app.agents.planner.service import PROPOSE_SCOPE
from app.services.pending_cards import read_pending
from app.services.plans import DECIDE_SCOPE, commit_decision
from app.services.trips import TripError, bind_user
from tools.m11_r7_qa import CLOCK, MINT_NATURAL, QaApp, headers, plan_body, write_counts

ZONE = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 10, 4, 19, 0, tzinfo=ZONE)
T1 = "河岸散步想挪晚一些。"
T2 = "那就 19:26。"
T3 = "改到 19:15 吧。另外把窗台薄荷收进手账，重新做一本。"


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise AssertionError(code)


@pytest.fixture
def qa():
    app = QaApp()
    try:
        yield app
    finally:
        app.close()


def _open(qa: QaApp, *, mint_text: str = MINT_NATURAL):
    username, password, owner = qa.provision("r11")
    csrf = qa.login(username, password)
    seed = qa.seed(csrf, owner, mint_text=mint_text)
    trip = uuid.UUID(seed["trip_id"])
    thread = "th-" + uuid.uuid4().hex[:8]
    port = ProjectPort(qa.app.state.runtime, owner, trip, thread)
    scope = Scope(str(owner), str(trip), thread)
    return username, password, owner, trip, seed, csrf, port, scope


def _use_loop(monkeypatch):
    monkeypatch.setenv("TM_COMPANION_LOOP", "1")
    monkeypatch.setenv("TM_COMPANION_LOOP_SIM", "1")


def _turn(qa: QaApp, csrf: str, trip_id: str, text: str, thread_id: str | None = None) -> dict:
    body = {"text": text, "persona": "gentle", "trip_id": trip_id}
    if thread_id:
        body["thread_id"] = thread_id
    response = qa.client.post("/api/v1/turns", headers=headers(csrf), json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _reject_proposal(qa: QaApp, csrf: str, proposal: dict) -> None:
    response = qa.client.post(
        f"/api/v1/proposals/{proposal['proposal_id']}/decisions",
        headers={**headers(csrf), "If-Match": f'"{proposal["base_revision"]}"'},
        json={"decision": "reject", "base_revision": proposal["base_revision"], "preview_ref": proposal["preview_ref"]},
    )
    assert response.status_code == 200, response.text


def _three_turns(qa: QaApp, csrf: str, trip_id: str):
    first = _turn(qa, csrf, trip_id, T1)
    assert first.get("action") == "plan.ask" and "几点" in first["text"]
    second = _turn(qa, csrf, trip_id, T2, first["thread_id"])
    assert "19:25" in second["text"] and "proposal" not in second
    third = _turn(qa, csrf, trip_id, T3, first["thread_id"])
    assert third.get("proposal") and third.get("journal_card")
    return first, third


def _insert_version(qa: QaApp, owner: uuid.UUID, trip_id: uuid.UUID, mutate=None) -> int:
    """向正式版本表追加下一版，模拟另一笔已提交的行程变更。"""
    runtime = qa.app.state.runtime
    with runtime.engine.begin() as conn:
        bind_user(conn, owner, runtime.environment)
        row = conn.execute(
            text("SELECT * FROM app.plan_versions WHERE trip_id = :trip ORDER BY revision DESC LIMIT 1"),
            {"trip": trip_id},
        ).mappings().one()
        payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
        if mutate:
            mutate(payload)
        new_rev = int(row["revision"]) + 1
        conn.execute(
            text(
                """
                INSERT INTO app.plan_versions (
                  environment, trip_id, revision, owner_id, status, known_fen, unknown_slots, remaining_fen, payload
                )
                VALUES (
                  :environment, :trip_id, :revision, :owner_id, :status, :known_fen,
                  CAST(:unknown AS jsonb), :remaining_fen, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "environment": runtime.environment,
                "trip_id": trip_id,
                "revision": new_rev,
                "owner_id": owner,
                "status": row["status"],
                "known_fen": row["known_fen"],
                "unknown": json.dumps(row["unknown_slots"]),
                "remaining_fen": row["remaining_fen"],
                "payload": json.dumps(payload, ensure_ascii=False),
            },
        )
        conn.execute(
            text("UPDATE app.trips SET revision = :revision WHERE id = :id"),
            {"revision": new_rev, "id": trip_id},
        )
    return new_rev


class _ScriptModel:
    """按用户原话和工具回执决定下一步的本地替身，不访问网络。"""

    def __init__(self, mode: str = "auto"):
        self.mode = mode
        self.calls = 0

    def _call(self, name: str, args: dict) -> dict:
        return {
            "tool_calls": [
                {
                    "id": f"m11r11_{self.calls}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                }
            ]
        }

    def __call__(self, *, messages, tools):
        self.calls += 1
        user = json.loads(messages[1]["content"])
        text = str(user.get("text") or "")
        focus = user.get("focus") or {}
        receipts = [json.loads(item["content"]) for item in messages if item.get("role") == "tool"]
        last = receipts[-1] if receipts else {}

        if text == T1:
            if "activities" not in last:
                return self._call("itinerary", {})
            walk = next(item for item in last["activities"] if item["name"] == "河岸散步")
            return self._call("clarify", {"slot": "time", "target": walk["id"]})

        clock = "19:15" if "19:15" in text else "19:26"
        named = "河岸散步" in text
        if not named and self.mode != "read":
            if not receipts:
                return self._call("preview_move", {"target": str(focus.get("target") or "a1"), "start": clock})
            return self._call("finish", {})
        if not receipts or "activities" not in last:
            if receipts and "code" in last:
                return self._call("finish", {})
            return self._call("itinerary", {})
        walk = next(item for item in last["activities"] if item["name"] == "河岸散步")
        return self._call("preview_move", {"target": walk["id"], "start": clock})


def _script(mode: str):
    def model(**kwargs):
        # 每次请求都使用新的替身，内部只根据已收到的消息和回执决定。
        return _ScriptModel(mode)(**kwargs)

    model.__name__ = "script_model"
    return model


# ---------------------------------------------------------------------------
# P0 凭据与业务幂等编号
# ---------------------------------------------------------------------------


def test_p0_bridge_live_check_keeps_business_key_separate(qa, monkeypatch):
    provider_marker = "fake-provider-" + uuid.uuid4().hex
    monkeypatch.setenv("TM_COMPANION_LOOP_SIM", "0")
    monkeypatch.setenv("TM_AGENT_LOOP_LIVE", "1")
    monkeypatch.setenv("DASHSCOPE_BASE_URL", "http://offline.invalid")
    monkeypatch.setenv("DASHSCOPE_API_KEY", provider_marker)
    monkeypatch.setenv("TM_COMPANION_LOOP_MODEL", "qwen-plus")
    import app.agents.loop.limit as limit_mod
    import app.agents.loop.transport as transport_mod

    begin_calls = {"n": 0}

    def begin_turn(ledger, *, thread):
        begin_calls["n"] += 1
        return begin_calls["n"]

    monkeypatch.setattr(limit_mod, "begin_turn", begin_turn)
    monkeypatch.setattr(transport_mod, "live_ledger_path", lambda: "/tmp/r11-offline-ledger")
    monkeypatch.setattr(bridge, "_model", lambda *args, **kwargs: (_ScriptModel("read"), "offline"))

    seen = []

    def create_spy(runtime, owner_id, trip_id, key, body):
        seen.append(key)
        return {
            "status": "needs_confirmation",
            "proposal_id": str(uuid.uuid4()),
            "preview_ref": "preview_r11",
            "base_revision": int(body["base_revision"]),
        }

    monkeypatch.setattr(bridge, "create_proposal", create_spy)
    _username, _password, owner, trip, _seed, _csrf, _port, _scope = _open(qa)
    runtime = qa.app.state.runtime
    text = "河岸散步改到 19:15 吧。"
    keys = ["r11-req-A", "r11-req-B", "r11-req-A"]
    for index, key in enumerate(keys):
        asyncio.run(bridge.run_companion_loop(runtime, owner, trip, f"th-p0-{index % 2}", text, key))
    _require(begin_calls["n"] == 3, "P0_CONFIG_BRANCH_NOT_EXECUTED")
    _require(len(seen) == 3, "P0_PROPOSAL_SERVICE_NOT_CALLED")
    _require(all(provider_marker not in item for item in seen), "P0_PROVIDER_CREDENTIAL_IN_BUSINESS_KEY")
    _require(seen[0] != seen[1], "P0_DIFFERENT_REQUESTS_COLLIDE")
    _require(seen[0] == seen[2], "P0_SAME_REQUEST_NOT_IDEMPOTENT")


def test_p0_provider_marker_not_persisted_in_business_records(qa, monkeypatch):
    provider_marker = "fake-provider-" + uuid.uuid4().hex
    monkeypatch.setenv("TM_COMPANION_LOOP_SIM", "0")
    monkeypatch.setenv("TM_AGENT_LOOP_LIVE", "1")
    monkeypatch.setenv("DASHSCOPE_BASE_URL", "http://offline.invalid")
    monkeypatch.setenv("DASHSCOPE_API_KEY", provider_marker)
    monkeypatch.setenv("TM_COMPANION_LOOP_MODEL", "qwen-plus")
    import app.agents.loop.limit as limit_mod
    import app.agents.loop.transport as transport_mod

    monkeypatch.setattr(limit_mod, "begin_turn", lambda ledger, *, thread: 1)
    monkeypatch.setattr(transport_mod, "live_ledger_path", lambda: "/tmp/r11-offline-ledger")
    monkeypatch.setattr(bridge, "_model", lambda *args, **kwargs: (_ScriptModel("read"), "offline"))
    _username, _password, owner, trip, _seed, _csrf, _port, _scope = _open(qa)
    runtime = qa.app.state.runtime
    result = asyncio.run(bridge.run_companion_loop(runtime, owner, trip, "th-p0-store", "河岸散步改到 19:15 吧。", "r11-req-store"))
    _require(bool(result.get("proposal")), "P0_REAL_PROPOSAL_NOT_CREATED")
    with runtime.engine.begin() as conn:
        bind_user(conn, owner, runtime.environment)
        count = conn.execute(
            text("SELECT count(*) FROM app.idempotency WHERE owner_id = :owner AND scope LIKE :scope AND key LIKE :pattern"),
            {"owner": owner, "scope": PROPOSE_SCOPE + ":%", "pattern": f"%{provider_marker}%"},
        ).scalar_one()
        total = conn.execute(
            text("SELECT count(*) FROM app.idempotency WHERE owner_id = :owner AND scope LIKE :scope"),
            {"owner": owner, "scope": PROPOSE_SCOPE + ":%"},
        ).scalar_one()
    _require(int(count) == 0, "P0_PROVIDER_MARKER_PERSISTED_IN_IDEMPOTENCY")
    _require(int(total) >= 1, "P0_IDEMPOTENCY_ROW_MISSING")


def test_p0_business_proposal_replay_conflict_and_cross_scope(qa):
    _u, _p, owner_a, trip_a, seed_a, csrf_a, _port, _scope = _open(qa)
    runtime = qa.app.state.runtime
    key = "r11-biz-" + uuid.uuid4().hex
    goal = {"keep_locks": True, "reschedule": {"activity_id": seed_a["walk_id"], "start": "19:15"}}
    first = qa.client.post(
        f"/api/v1/trips/{trip_a}/proposals",
        headers=headers(csrf_a, key),
        json={"base_revision": 1, "goal": goal},
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["status"] == "needs_confirmation"
    replay = qa.client.post(
        f"/api/v1/trips/{trip_a}/proposals",
        headers=headers(csrf_a, key),
        json={"base_revision": 1, "goal": goal},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["proposal_id"] == first_body["proposal_id"]
    changed = qa.client.post(
        f"/api/v1/trips/{trip_a}/proposals",
        headers=headers(csrf_a, key),
        json={"base_revision": 1, "goal": {**goal, "reschedule": {**goal["reschedule"], "start": "19:20"}}},
    )
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "IDEMPOTENCY_MISMATCH"
    counts_a = write_counts(runtime, owner_a, trip_a)
    assert counts_a["proposals"] == 1

    # 同一账号的第二趟旅行：复用同一业务编号必须得到自己的提案。
    created = qa.client.post("/api/v1/trips", headers=headers(csrf_a), json={"title": "虚构河岸第二趟"})
    trip_a2 = uuid.UUID(created.json()["trip_id"])
    planned = qa.client.post(
        f"/api/v1/trips/{trip_a2}/plan",
        headers=headers(csrf_a),
        json={"plan": plan_body(travel=20, walk_id=seed_a["walk_id"], return_id=seed_a["return_id"], swap=False)},
    )
    assert planned.status_code == 200, planned.text
    second_trip = qa.client.post(
        f"/api/v1/trips/{trip_a2}/proposals",
        headers=headers(csrf_a, key),
        json={"base_revision": 1, "goal": goal},
    )
    _require(second_trip.status_code == 200, "P0_CROSS_TRIP_SAME_KEY_REJECTED")
    second_body = second_trip.json()
    _require(second_body["proposal_id"] != first_body["proposal_id"], "P0_CROSS_TRIP_PROPOSAL_REUSED")
    _require(second_body["trip_id"] == str(trip_a2), "P0_CROSS_TRIP_PROPOSAL_SCOPE_WRONG")
    _require(write_counts(runtime, owner_a, trip_a2)["proposals"] == 1, "P0_CROSS_TRIP_PROPOSAL_NOT_CREATED")

    # 不同账号使用同一业务编号：互不复用，且不能读取或确认别人的提案。
    user_b, pass_b, owner_b = qa.provision("r11b")
    csrf_b = qa.login(user_b, pass_b)
    seed_b = qa.seed(csrf_b, owner_b, mint_text=MINT_NATURAL)
    trip_b = uuid.UUID(seed_b["trip_id"])
    goal_b = {"keep_locks": True, "reschedule": {"activity_id": seed_b["walk_id"], "start": "19:15"}}
    other_user = qa.client.post(
        f"/api/v1/trips/{trip_b}/proposals",
        headers=headers(csrf_b, key),
        json={"base_revision": 1, "goal": goal_b},
    )
    assert other_user.status_code == 200, other_user.text
    _require(other_user.json()["proposal_id"] != first_body["proposal_id"], "P0_CROSS_USER_PROPOSAL_REUSED")
    denied_read = qa.client.get(f"/api/v1/proposals/{first_body['proposal_id']}", headers=headers(csrf_b))
    assert denied_read.status_code == 404
    denied_decide = qa.client.post(
        f"/api/v1/proposals/{first_body['proposal_id']}/decisions",
        headers={**headers(csrf_b), "If-Match": '"1"'},
        json={"decision": "accept", "base_revision": 1, "preview_ref": first_body["preview_ref"]},
    )
    assert denied_decide.status_code == 404


# ---------------------------------------------------------------------------
# 跨版本与焦点一致性
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["read", "skip"])
def test_v1_focus_v2_time_only_has_no_card_and_no_writes(qa, monkeypatch, mode):
    _use_loop(monkeypatch)
    monkeypatch.setattr(bridge, "_model", lambda *args, **kwargs: (_ScriptModel(mode), "simulated"))
    _u, _p, owner, trip, seed, csrf, _port, _scope = _open(qa)
    runtime = qa.app.state.runtime
    first = _turn(qa, csrf, str(trip), T1)
    thread_id = first["thread_id"]
    _insert_version(qa, owner, trip)
    before = write_counts(runtime, owner, trip)
    response = qa.client.post(
        "/api/v1/turns",
        headers=headers(csrf),
        json={"text": "那就 19:15。", "persona": "gentle", "trip_id": str(trip), "thread_id": thread_id},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    after = write_counts(runtime, owner, trip)
    _require("proposal" not in body and "journal_card" not in body, "STALE_FOCUS_CREATED_CARD")
    _require(body.get("needs_confirm") is False, "STALE_FOCUS_NEEDS_CONFIRM")
    _require("可改为" not in str(body.get("text") or ""), "STALE_REPLY_CLAIMS_CARD")
    _require(after == before, "STALE_FOCUS_CHANGED_BUSINESS_STATE")
    pending = read_pending(runtime, str(owner), str(trip))
    _require("ask" not in pending and "spoken" not in pending, "STALE_FOCUS_LEFT_PENDING_ASK")
    _require("proposal" not in pending, "STALE_FOCUS_LEFT_PENDING_PROPOSAL")
    saved = runtime.loop_sessions.get(
        f"loop-session:{runtime.environment}:{owner}:{trip}:{thread_id}"
    )
    if saved:
        data = json.loads(saved)
        _require(not data.get("focus"), "STALE_FOCUS_PERSISTED")


def test_v1_followup_v1_conflict_and_fit_paths_count_prerequisite(qa, monkeypatch):
    _use_loop(monkeypatch)
    # 跳过先读：一次内部补读，一次模型调用，给出真实返程上限，不生成卡。
    monkeypatch.setattr(bridge, "_model", lambda *args, **kwargs: (_ScriptModel("skip"), "simulated"))
    _u, _p, owner, trip, _seed, csrf, _port, _scope = _open(qa)
    runtime = qa.app.state.runtime
    before = write_counts(runtime, owner, trip)
    first = _turn(qa, csrf, str(trip), T1)
    direct = _turn(qa, csrf, str(trip), T2, first["thread_id"])
    direct_saved = json.loads(
        runtime.loop_sessions[f"loop-session:{runtime.environment}:{owner}:{trip}:{first['thread_id']}"]
    )
    prereq = [step for step in direct_saved.get("trace") or [] if step.get("origin") == "server_prerequisite"]
    model_steps = [step for step in direct_saved.get("trace") or [] if step.get("call_id")]
    _require("19:25" in direct["text"] and "14 分钟" in direct["text"], "V1_DIRECT_WINDOW_WRONG")
    _require("proposal" not in direct and "可改为" not in direct["text"], "V1_DIRECT_UNEXPECTED_CARD")
    _require(len(prereq) == 1 and prereq[0].get("tool") == "itinerary", "V1_DIRECT_PREREQUISITE_COUNT")
    _require(len(model_steps) == 1 and model_steps[0].get("tool") == "preview_move", "V1_DIRECT_MODEL_CALLS")
    _require(write_counts(runtime, owner, trip) == before, "V1_DIRECT_MODIFIED_STATE")

    # 模型先读：零补读，两次模型调用，可预览 19:15。
    _u2, _p2, owner2, trip2, _seed2, csrf2, _port2, _scope2 = _open(qa)
    first2 = _turn(qa, csrf2, str(trip2), T1)
    monkeypatch.setattr(bridge, "_model", lambda *args, **kwargs: (_ScriptModel("read"), "simulated"))
    normal = _turn(qa, csrf2, str(trip2), "那就 19:15。", first2["thread_id"])
    normal_saved = json.loads(
        runtime.loop_sessions[f"loop-session:{runtime.environment}:{owner2}:{trip2}:{first2['thread_id']}"]
    )
    prereq2 = [step for step in normal_saved.get("trace") or [] if step.get("origin") == "server_prerequisite"]
    model_steps2 = [step for step in normal_saved.get("trace") or [] if step.get("call_id")]
    _require(bool(normal.get("proposal")), "V1_NORMAL_MISSING_PREVIEW")
    card = (normal.get("proposal") or {}).get("summary") or ""
    _require("19:15" in card and "19:45" in card, "V1_NORMAL_WINDOW_WRONG")
    _require(len(prereq2) == 0, "V1_NORMAL_UNEXPECTED_PREREQUISITE")
    _require(len(model_steps2) == 2, "V1_NORMAL_MODEL_CALLS")


def test_v2_explicit_named_request_can_preview_after_current_checks(qa, monkeypatch):
    _use_loop(monkeypatch)
    monkeypatch.setattr(bridge, "_model", lambda *args, **kwargs: (_ScriptModel("read"), "simulated"))
    _u, _p, owner, trip, _seed, csrf, _port, _scope = _open(qa)
    runtime = qa.app.state.runtime
    first = _turn(qa, csrf, str(trip), T1)
    _insert_version(qa, owner, trip)
    body = _turn(qa, csrf, str(trip), "河岸散步改到 19:15 吧。", first["thread_id"])
    _require(bool(body.get("proposal")), "V2_EXPLICIT_NAMED_NO_PREVIEW")
    _require(body["proposal"].get("base_revision") == 2, "V2_EXPLICIT_NAMED_WRONG_REVISION")
    _require("19:15" in (body["proposal"].get("summary") or ""), "V2_EXPLICIT_NAMED_WRONG_TIME")
    _require(write_counts(runtime, owner, trip)["plan_revision"] == 2, "V2_EXPLICIT_NAMED_PLAN_CHANGED")


def test_focus_safety_missing_bool_expired_thread_and_reorder(qa):
    _u, _p, owner, trip, seed, _csrf, _port, scope = _open(qa)
    runtime = qa.app.state.runtime
    now = runtime.clock()
    port = ProjectPort(runtime, owner, trip, scope.thread)
    plan = port.itinerary(scope)
    walk = next(item for item in plan["activities"] if item["name"] == "河岸散步")
    base_saved = {
        "slot": "time",
        "stable": seed["walk_id"],
        "target": walk["id"],
        "revision": plan["revision"],
        "user": str(owner),
        "trip": str(trip),
        "thread": scope.thread,
        "expires": (now + timedelta(minutes=10)).isoformat(),
    }
    for label, patch in (
        ("MISSING_REVISION", {"revision": None}),
        ("BOOL_REVISION_TRUE", {"revision": True}),
        ("BOOL_REVISION_FALSE", {"revision": False}),
    ):
        saved = deepcopy(base_saved)
        if patch["revision"] is None:
            saved.pop("revision", None)
        else:
            saved["revision"] = patch["revision"]
        result = bridge._stable_focus(port, {"focus": saved}, plan, scope, now)
        _require(not result, f"FOCUS_INVALID_BORROWED_REVISION:{label}")
    expired = deepcopy(base_saved)
    expired.pop("revision", None)
    expired["expires"] = (now - timedelta(minutes=1)).isoformat()
    _require(not bridge._stable_focus(port, {"focus": expired}, plan, scope, now), "FOCUS_EXPIRED_BORROWED_REVISION")
    other_thread = deepcopy(base_saved)
    other_thread["thread"] = "other-thread"
    _require(not bridge._stable_focus(port, {"focus": other_thread}, plan, scope, now), "FOCUS_CROSS_THREAD_ACCEPTED")

    # 合法重排：按稳定 ID 重新绑定到当前别名，不误认别的活动或同名活动。
    with runtime.engine.begin() as conn:
        bind_user(conn, owner, runtime.environment)
        row = conn.execute(
            text("SELECT payload FROM app.plan_versions WHERE trip_id = :trip ORDER BY revision DESC LIMIT 1"),
            {"trip": trip},
        ).mappings().one()
        payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
        payload["activities"].reverse()
        conn.execute(
            text("UPDATE app.plan_versions SET payload = CAST(:payload AS jsonb) WHERE trip_id = :trip AND revision = :rev"),
            {"payload": json.dumps(payload, ensure_ascii=False), "trip": trip, "rev": 1},
        )
    reordered_port = ProjectPort(runtime, owner, trip, scope.thread)
    reordered_plan = reordered_port.itinerary(scope)
    rebound = bridge._stable_focus(reordered_port, {"focus": base_saved}, reordered_plan, scope, now)
    walk_again = next(item for item in reordered_plan["activities"] if item["name"] == "河岸散步")
    _require(bool(rebound), "FOCUS_REORDER_LOST")
    _require(rebound.get("target") == walk_again["id"], "FOCUS_REORDER_WRONG_ALIAS")
    _require(reordered_port.activity_alias.get(rebound.get("target")) == seed["walk_id"], "FOCUS_REORDER_WRONG_STABLE")


def _prepared_stage_result(qa, owner, trip, port, scope, *, bump: bool, extra_cards: bool = True):
    view = port.itinerary(scope)
    walk = next(item for item in view["activities"] if item["name"] == "河岸散步")
    source_view = port.sources(scope)
    mint = next(item for item in source_view["sources"] if item["label"] == "窗台薄荷")
    if bump:
        _insert_version(qa, owner, trip)
    cards = [
        {
            "domain": "plan",
            "needs_confirm": True,
            "revision": view["revision"],
            "target": walk["id"],
            "start": "19:15",
            "end": "19:45",
            "summary": "河岸散步可改为 19:15–19:45，待确认。",
        }
    ]
    if extra_cards:
        cards.append(
            {
                "domain": "journal",
                "needs_confirm": True,
                "revision": source_view["revision"],
                "ops": [
                    {"op": "journal.include", "source": mint["id"]},
                    {"op": "journal.build", "scope": "current_trip"},
                ],
                "summary": "拟加入“窗台薄荷”，再重排手账，待确认。",
            }
        )
    return {
        "status": "preview",
        "cards": cards,
        "messages": [],
        "trace": [],
        "details": {},
    }


@pytest.mark.parametrize("mode", ["bump_plan", "version_conflict_exception"])
def test_stage_after_card_before_proposal_preserves_journal_and_rejects_old_plan(qa, monkeypatch, mode):
    monkeypatch.setenv("TM_COMPANION_LOOP_SIM", "1")
    monkeypatch.delenv("TM_AGENT_LOOP_LIVE", raising=False)
    _u, _p, owner, trip, _seed, csrf, port, scope = _open(qa)
    runtime = qa.app.state.runtime
    before = write_counts(runtime, owner, trip)

    def fake_run_turn(session, scope_arg, spoken, model, services, max_steps=6, settle=None, now=None):
        return _prepared_stage_result(qa, owner, trip, services, scope_arg, bump=(mode == "bump_plan"))

    monkeypatch.setattr(bridge, "run_turn", fake_run_turn)
    if mode == "version_conflict_exception":
        def conflict(*args, **kwargs):
            raise TripError(409, "VERSION_CONFLICT")
        monkeypatch.setattr(bridge, "create_proposal", conflict)
    view = asyncio.run(
        bridge.run_companion_loop(runtime, owner, trip, scope.thread, "改到 19:15 吧。另外把窗台薄荷收进手账，重新做一本。", "r11-stage-" + mode)
    )
    _require(view.get("proposal") is None, "STAGE_STALE_PLAN_PROPOSAL_CREATED")
    _require("河岸散步可改为 19:15–19:45" not in str(view.get("text") or ""), "STAGE_WRAPPED_OLD_SUMMARY")
    _require("行程已变化" in str(view.get("text") or ""), "STAGE_STALE_TEXT_MISSING")
    _require(bool(view.get("journal_card")), "STAGE_DROPPED_JOURNAL_CARD")
    pending = read_pending(runtime, str(owner), str(trip))
    _require("proposal" not in pending and bool(pending.get("journal_card")), "STAGE_PENDING_NOT_CLEAN")
    counts_after_stage = write_counts(runtime, owner, trip)
    expected_revision = 2 if mode == "bump_plan" else 1
    _require(counts_after_stage["proposals"] == before["proposals"], "STAGE_CREATED_OLD_PROPOSAL")
    _require(counts_after_stage["plan_revision"] == expected_revision, "STAGE_PLAN_VERSION_NOT_PRESERVED")

    card_id = view["journal_card"]["card_id"]
    accepted = qa.client.post(
        f"/api/v1/trips/{trip}/loop-journal/{card_id}/decisions",
        headers=headers(csrf, "r11-stage-accept-" + mode),
        json={"decision": "accept"},
    )
    assert accepted.status_code == 200, accepted.text
    final = write_counts(runtime, owner, trip)
    _require(final["grants"] == before["grants"] + 1, "STAGE_JOURNAL_GRANT_WRONG")
    _require(final["books"] == before["books"] + 1, "STAGE_JOURNAL_BOOK_WRONG")
    _require(final["plan_revision"] == expected_revision, "STAGE_JOURNAL_CHANGED_PLAN")


def test_stage_only_swallows_exact_version_conflict(qa, monkeypatch):
    monkeypatch.setenv("TM_COMPANION_LOOP_SIM", "1")
    monkeypatch.delenv("TM_AGENT_LOOP_LIVE", raising=False)
    for code, status in (("DEPENDENCY_UNAVAILABLE", 503), ("FORBIDDEN", 403)):
        _u, _p, owner, trip, _seed, _csrf, port, scope = _open(qa)
        runtime = qa.app.state.runtime

        def fake_run_turn(session, scope_arg, spoken, model, services, max_steps=6, settle=None, now=None):
            return _prepared_stage_result(qa, owner, trip, services, scope_arg, bump=False)

        def fail(*args, **kwargs):
            raise TripError(status, code)

        monkeypatch.setattr(bridge, "run_turn", fake_run_turn)
        monkeypatch.setattr(bridge, "create_proposal", fail)
        try:
            asyncio.run(bridge.run_companion_loop(runtime, owner, trip, scope.thread, T3, "r11-err-" + code))
        except TripError as exc:
            _require(exc.code == code, "STAGE_OTHER_ERROR_TRANSFORMED")
        else:
            raise AssertionError("STAGE_NON_VERSION_ERROR_SWALLOWED")


# ---------------------------------------------------------------------------
# 确认顺序、并发与手账幂等/撤回
# ---------------------------------------------------------------------------


def test_confirmation_after_version_change_rejects_old_plan_and_keeps_journal(qa, monkeypatch):
    _use_loop(monkeypatch)
    _u, _p, owner, trip, seed, csrf, _port, _scope = _open(qa)
    runtime = qa.app.state.runtime
    _first, third = _three_turns(qa, csrf, str(trip))
    old_proposal = third["proposal"]
    journal_card = third["journal_card"]

    # 另一份提案先把正式行程推进到 v2。
    bump = qa.client.post(
        f"/api/v1/trips/{trip}/proposals",
        headers=headers(csrf, "r11-bump"),
        json={"base_revision": 1, "goal": {"keep_locks": True, "reschedule": {"activity_id": seed["walk_id"], "start": "17:30"}}},
    )
    assert bump.status_code == 200 and bump.json()["status"] == "needs_confirmation", bump.text
    accepted_bump = qa.client.post(
        f"/api/v1/proposals/{bump.json()['proposal_id']}/decisions",
        headers={**headers(csrf, "r11-bump-accept"), "If-Match": '"1"'},
        json={"decision": "accept", "base_revision": 1, "preview_ref": bump.json()["preview_ref"]},
    )
    assert accepted_bump.status_code == 200 and accepted_bump.json()["revision"] == 2, accepted_bump.text
    before_fail = write_counts(runtime, owner, trip)

    stale = qa.client.post(
        f"/api/v1/proposals/{old_proposal['proposal_id']}/decisions",
        headers={**headers(csrf, "r11-stale-confirm"), "If-Match": '"1"'},
        json={"decision": "accept", "base_revision": 1, "preview_ref": old_proposal["preview_ref"]},
    )
    assert stale.status_code in {409, 412}
    assert stale.json()["error"]["code"] in {"VERSION_CONFLICT", "PRECONDITION"}
    after_fail = write_counts(runtime, owner, trip)
    _require(after_fail == before_fail, "STALE_CONFIRM_CHANGED_COUNTS")
    pending = qa.client.get(f"/api/v1/trips/{trip}/pending-cards", headers=headers(csrf)).json()
    _require("proposal" not in pending, "STALE_CONFIRM_LEFT_PENDING_PROPOSAL")
    _require((pending.get("journal_card") or {}).get("card_id") == journal_card["card_id"], "STALE_CONFIRM_DROPPED_JOURNAL")

    accepted = qa.client.post(
        f"/api/v1/trips/{trip}/loop-journal/{journal_card['card_id']}/decisions",
        headers=headers(csrf, "r11-journal-after-stale"),
        json={"decision": "accept"},
    )
    assert accepted.status_code == 200, accepted.text
    final = write_counts(runtime, owner, trip)
    _require(final["plan_revision"] == 2, "STALE_PLAN_CONFIRM_CHANGED_PLAN")
    _require(final["grants"] == before_fail["grants"] + 1, "STALE_PLAN_BLOCKED_JOURNAL_GRANT")
    _require(final["books"] == before_fail["books"] + 1, "STALE_PLAN_BLOCKED_JOURNAL_BOOK")


def test_confirmation_reverse_order_journal_failure_keeps_plan(qa, monkeypatch):
    _use_loop(monkeypatch)
    _u, _p, owner, trip, seed, csrf, _port, _scope = _open(qa)
    runtime = qa.app.state.runtime
    _first, third = _three_turns(qa, csrf, str(trip))
    before = write_counts(runtime, owner, trip)
    revoked = qa.client.post(
        f"/api/v1/quests/{seed['quest_id']}/actions",
        headers=headers(csrf, "r11-revoke-before-confirm"),
        json={"action": "forget"},
    )
    assert revoked.status_code == 200, revoked.text
    failed = qa.client.post(
        f"/api/v1/trips/{trip}/loop-journal/{third['journal_card']['card_id']}/decisions",
        headers=headers(csrf, "r11-journal-fail"),
        json={"decision": "accept"},
    )
    assert failed.status_code == 409 and failed.json()["error"]["code"] == "SOURCE_CHANGED"
    _require(write_counts(runtime, owner, trip) == before, "JOURNAL_FAILURE_CHANGED_COUNTS")
    pending = qa.client.get(f"/api/v1/trips/{trip}/pending-cards", headers=headers(csrf)).json()
    _require("journal_card" not in pending, "JOURNAL_FAILURE_LEFT_CARD")
    _require((pending.get("proposal") or {}).get("proposal_id") == third["proposal"]["proposal_id"], "JOURNAL_FAILURE_DROPPED_PLAN")
    accepted = qa.client.post(
        f"/api/v1/proposals/{third['proposal']['proposal_id']}/decisions",
        headers={**headers(csrf, "r11-plan-after-journal-fail"), "If-Match": '"1"'},
        json={"decision": "accept", "base_revision": 1, "preview_ref": third["proposal"]["preview_ref"]},
    )
    assert accepted.status_code == 200 and accepted.json()["revision"] == 2, accepted.text
    final = write_counts(runtime, owner, trip)
    _require(final["plan_revision"] == 2, "JOURNAL_FAILURE_BLOCKED_PLAN")
    _require(final["grants"] == before["grants"] and final["books"] == before["books"], "JOURNAL_FAILURE_CHANGED_JOURNAL")


def _write_evidence(name: str, payload: dict) -> None:
    """只在指定目录落盘脱敏并发证据；不在仓库里写临时文件。"""
    target = os.environ.get("TM_R111_EVIDENCE_DIR", "").strip()
    if not target:
        return
    folder = Path(target)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _install_bind_barrier(monkeypatch, *, parties: int = 2, timeout: float = 10.0) -> dict:
    """两个独立连接在进入事务后集合；屏障中断明确记为失败，不吞掉异常。"""
    barrier = threading.Barrier(parties)
    original_bind = plans_service.bind_user
    lock = threading.Lock()
    state = {
        "storage": "local-isolated-postgresql",
        "parties": parties,
        "timeout_s": timeout,
        "thread_aliases": {},
        "connection_aliases": {},
        "thread_connections": {},
        "arrived_count": 0,
        "arrived": [],
        "released": [],
        "broken": False,
        "interrupted": [],
        "calls": 0,
    }

    def synced_bind(conn, owner_id, environment):
        original_bind(conn, owner_id, environment)
        tid = threading.get_ident()
        with lock:
            state["calls"] += 1
            index = state["calls"]
            if index <= parties:
                alias = state["thread_aliases"].setdefault(tid, f"thread-{len(state['thread_aliases']) + 1}")
                pid = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
                conn_alias = state["connection_aliases"].setdefault(int(pid), f"db-conn-{len(state['connection_aliases']) + 1}")
                state["thread_connections"][alias] = conn_alias
                state["arrived_count"] += 1
                state["arrived"].append(alias)
        if index <= parties:
            try:
                seat = barrier.wait(timeout=timeout)
            except threading.BrokenBarrierError:
                with lock:
                    state["broken"] = True
                    state["interrupted"].append(alias)
                raise
            with lock:
                state["released"].append({"thread": alias, "seat": seat, "connection": conn_alias})

    monkeypatch.setattr(plans_service, "bind_user", synced_bind)
    return state


def _race_summary(state: dict) -> dict:
    return {
        "storage": state["storage"],
        "parties": state["parties"],
        "barrier_timeout_s": state["timeout_s"],
        "barrier_arrived_count": state["arrived_count"],
        "barrier_arrived": list(state["arrived"]),
        "barrier_released": list(state["released"]),
        "barrier_broken": bool(state["broken"]),
        "barrier_interrupted": list(state["interrupted"]),
        "connection_aliases": sorted(set(state["connection_aliases"].values())),
        "thread_connections": dict(state["thread_connections"]),
    }


def test_two_concurrent_confirmations_with_barrier(qa, monkeypatch):
    _u, _p, owner, trip, seed, csrf, _port, _scope = _open(qa)
    runtime = qa.app.state.runtime
    created = qa.client.post(
        f"/api/v1/trips/{trip}/proposals",
        headers=headers(csrf, "r11-race-create"),
        json={"base_revision": 1, "goal": {"keep_locks": True, "reschedule": {"activity_id": seed["walk_id"], "start": "19:15"}}},
    )
    assert created.status_code == 200 and created.json()["status"] == "needs_confirmation", created.text
    proposal = created.json()
    proposal_id = uuid.UUID(proposal["proposal_id"])
    state = _install_bind_barrier(monkeypatch)
    outcomes = []
    errors = []
    result_lock = threading.Lock()

    def worker(key: str, key_alias: str):
        try:
            result = commit_decision(
                runtime,
                owner,
                proposal_id,
                key,
                "accept",
                1,
                proposal["preview_ref"],
                '"1"',
            )
            alias = state["thread_aliases"].get(threading.get_ident(), "thread-unknown")
            entry = {"thread": alias, "request": key_alias, "kind": "ok", "revision": int(result["revision"]), "status": result.get("status"), "decision": result.get("decision")}
            with result_lock:
                outcomes.append(entry)
        except TripError as exc:
            alias = state["thread_aliases"].get(threading.get_ident(), "thread-unknown")
            entry = {"thread": alias, "request": key_alias, "kind": "error", "code": exc.code, "status_code": exc.status}
            with result_lock:
                outcomes.append(entry)
        except Exception as exc:  # pragma: no cover - 明确记录替身失败
            alias = state["thread_aliases"].get(threading.get_ident(), "thread-unknown")
            with result_lock:
                errors.append({"thread": alias, "request": key_alias, "exception": type(exc).__name__})

    threads = []
    for index in range(2):
        thread = threading.Thread(target=worker, args=(f"r11-race-{index}", f"request-{index + 1}"), name=f"r11-race-{index}")
        threads.append(thread)
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner, runtime.environment)
        revisions = conn.execute(
            text("SELECT count(*), coalesce(max(revision), 0) FROM app.plan_versions WHERE trip_id = :trip"),
            {"trip": trip},
        ).one()
        proposal_row = conn.execute(
            text("SELECT status FROM app.plan_proposals WHERE id = :id"),
            {"id": proposal_id},
        ).one()
        outbox = conn.execute(
            text(
                "SELECT count(*) FROM app.outbox WHERE owner_id = :owner AND topic = 'plan.committed' AND payload->>'trip_id' = :trip"
            ),
            {"owner": owner, "trip": str(trip)},
        ).scalar_one()
        decide_rows = conn.execute(
            text("SELECT count(*) FROM app.idempotency WHERE owner_id = :owner AND scope = :scope AND key IN (:k1, :k2)"),
            {"owner": owner, "scope": DECIDE_SCOPE, "k1": "r11-race-0", "k2": "r11-race-1"},
        ).scalar_one()
    evidence = {
        "test": "same_proposal_double_confirmation",
        "race": _race_summary(state),
        "results": sorted(outcomes, key=lambda item: item["request"]),
        "unexpected_exceptions": sorted(errors, key=lambda item: item["request"]),
        "final_side_effects": {
            "plan_version_rows": int(revisions[0]),
            "max_revision": int(revisions[1]),
            "proposal_status": proposal_row[0],
            "outbox_plan_committed": int(outbox),
            "decide_idempotency_rows": int(decide_rows),
        },
    }
    _write_evidence("same-proposal-concurrency", evidence)
    _require(len(outcomes) == 2, "CONCURRENT_CONFIRM_DID_NOT_FINISH")
    _require(not state["broken"] and state["arrived_count"] == 2 and len(state["released"]) == 2, "CONCURRENT_CONFIRM_BARRIER_BLOCKED")
    _require(len(set(state["connection_aliases"].values())) == 2, "CONCURRENT_CONFIRM_CONNECTION_NOT_INDEPENDENT")
    _require(not errors, "CONCURRENT_CONFIRM_UNEXPECTED_EXCEPTION")
    _require(any(kind == "ok" for kind in (entry["kind"] for entry in outcomes)), "CONCURRENT_CONFIRM_NO_WINNER")
    allowed_error = {"VERSION_CONFLICT", "PROPOSAL_CLOSED", "PRECONDITION"}
    for entry in outcomes:
        if entry["kind"] == "error":
            _require(entry["code"] in allowed_error, "CONCURRENT_CONFIRM_WRONG_ERROR")
        else:
            _require(entry["revision"] == 2, "CONCURRENT_CONFIRM_WRONG_REVISION")
    _require(int(revisions[0]) == 2 and int(revisions[1]) == 2, "CONCURRENT_CONFIRM_VERSION_COUNT")
    _require(proposal_row[0] == "accepted", "CONCURRENT_CONFIRM_PROPOSAL_STATUS")
    _require(int(outbox) == 1, "CONCURRENT_CONFIRM_OUTBOX_DUPLICATE")
    _require(int(decide_rows) <= 1, "CONCURRENT_CONFIRM_IDEMPOTENCY_DUPLICATE")


def test_journal_confirm_replay_and_revoked_stale_card_no_regrant(qa, monkeypatch):
    _use_loop(monkeypatch)
    _u, _p, owner, trip, seed, csrf, _port, _scope = _open(qa)
    runtime = qa.app.state.runtime
    _first, third = _three_turns(qa, csrf, str(trip))
    _reject_proposal(qa, csrf, third["proposal"])
    card = third["journal_card"]
    before = write_counts(runtime, owner, trip)
    key = "r11-journal-accept-" + uuid.uuid4().hex
    accepted = qa.client.post(
        f"/api/v1/trips/{trip}/loop-journal/{card['card_id']}/decisions",
        headers=headers(csrf, key),
        json={"decision": "accept"},
    )
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    after = write_counts(runtime, owner, trip)
    _require(after["grants"] == before["grants"] + 1, "JOURNAL_ACCEPT_GRANT_COUNT")
    _require(after["books"] == before["books"] + 1, "JOURNAL_ACCEPT_BOOK_COUNT")
    _require(after["moments"] == before["moments"] + 1, "JOURNAL_ACCEPT_MOMENT_COUNT")
    with runtime.engine.begin() as conn:
        bind_user(conn, owner, runtime.environment)
        active_moments = conn.execute(
            text(
                "SELECT count(*) FROM app.journal_moments WHERE trip_id = :trip AND source_ref = :quest AND omitted = false"
            ),
            {"trip": trip, "quest": seed["quest_id"]},
        ).scalar_one()
        active_materials = conn.execute(
            text("SELECT count(*) FROM app.quest_materials WHERE quest_id = :quest AND revoked_at IS NULL"),
            {"quest": seed["quest_id"]},
        ).scalar_one()
    _require(int(active_moments) == 1, "JOURNAL_TARGET_MOMENT_COUNT")
    _require(int(active_materials) == 1, "JOURNAL_TARGET_MATERIAL_COUNT")
    replay = qa.client.post(
        f"/api/v1/trips/{trip}/loop-journal/{card['card_id']}/decisions",
        headers=headers(csrf, key),
        json={"decision": "accept"},
    )
    assert replay.status_code == 200 and replay.json().get("journal_id") == body.get("journal_id")
    _require(write_counts(runtime, owner, trip) == after, "JOURNAL_REPLAY_CHANGED_COUNTS")
    other_key = qa.client.post(
        f"/api/v1/trips/{trip}/loop-journal/{card['card_id']}/decisions",
        headers=headers(csrf, "r11-journal-other-" + uuid.uuid4().hex),
        json={"decision": "accept"},
    )
    assert other_key.status_code == 409 and other_key.json()["error"]["code"] == "ALREADY_DECIDED"
    _require(write_counts(runtime, owner, trip) == after, "JOURNAL_OTHER_KEY_CHANGED_COUNTS")

    # 另一趟：卡片生成后来源撤回，旧卡不能重新授权或成书。
    _u2, _p2, owner2, trip2, seed2, csrf2, _port2, _scope2 = _open(qa)
    _first2, third2 = _three_turns(qa, csrf2, str(trip2))
    _reject_proposal(qa, csrf2, third2["proposal"])
    before2 = write_counts(runtime, owner2, trip2)
    revoked = qa.client.post(
        f"/api/v1/quests/{seed2['quest_id']}/actions",
        headers=headers(csrf2, "r11-revoke-card"),
        json={"action": "forget"},
    )
    assert revoked.status_code == 200, revoked.text
    stale = qa.client.post(
        f"/api/v1/trips/{trip2}/loop-journal/{third2['journal_card']['card_id']}/decisions",
        headers=headers(csrf2, "r11-stale-journal"),
        json={"decision": "accept"},
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "SOURCE_CHANGED"
    _require(write_counts(runtime, owner2, trip2) == before2, "REVOKED_CARD_CHANGED_COUNTS")
    pending2 = qa.client.get(f"/api/v1/trips/{trip2}/pending-cards", headers=headers(csrf2)).json()
    _require("journal_card" not in pending2, "REVOKED_CARD_STILL_PENDING")
    stale_retry = qa.client.post(
        f"/api/v1/trips/{trip2}/loop-journal/{third2['journal_card']['card_id']}/decisions",
        headers=headers(csrf2, "r11-stale-journal-retry"),
        json={"decision": "accept"},
    )
    assert stale_retry.status_code == 404
    _require(write_counts(runtime, owner2, trip2) == before2, "REVOKED_CARD_REGRANTED_ON_RETRY")
