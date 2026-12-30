"""行程合理性检查与自动重排验收（隔离 fixture，本地路线替身）。

覆盖参考套件 A01-A21、A24、A26 的核心链路：
- 只读体检不生成提案、不写正式版本；
- strict 不联动、reflow 仅前向顺延可移动后续站并遇固定锚点停止；
- resize / shift_after / remove 改查新相邻边 / 未知或过期路程；
- 路程证据过期后确认被拒，重新预览会给出新的边界；
- 确认、幂等重放、版本与提交事件只产生一次。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from app.agents.agent.model import ScriptedAgentModel, final_message, tool_call
from app.services.route_recommend import seed_route_fixture
from app.services.trips import bind_user
from tools.m11_r7_qa import CLOCK, QaApp, headers, write_counts

ZONE = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=ZONE)


def _h(csrf: str, key: str | None = None) -> dict[str, str]:
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


def _base_plan(*, dinner_reserved: bool = False) -> dict:
    return {
        "city": "青禾市",
        "party_size": 1,
        "budget_fen": 100000,
        "days": 1,
        "dates": ["2026-12-18"],
        "costs": [],
        "activities": [
            {
                "id": "M", "name": "博物馆", "place": "博物馆", "ref": "M",
                "day": 1, "start": "16:00", "end": "17:00", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
            {
                "id": "D", "name": "晚餐", "place": "晚餐", "ref": "D",
                "day": 1, "start": "17:40", "end": "18:20", "kind": "visit",
                "status": "planned", "locked": False, "reservation": dinner_reserved, "buffer_s": 0,
            },
            {
                "id": "W", "name": "河岸散步", "place": "河岸", "ref": "W",
                "day": 1, "start": "18:45", "end": "19:15", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
            {
                "id": "R", "name": "返程发车", "place": "返程", "ref": "R",
                "day": 1, "start": "20:30", "end": "20:30", "kind": "return",
                "status": "confirmed", "locked": True, "reservation": False, "buffer_s": 900,
            },
        ],
    }


DEFAULT_LEGS = {
    ("M", "D"): 1200,
    ("M", "C"): 600,
    ("C", "D"): 1200,
    ("D", "W"): 900,
    ("W", "R"): 1200,
}


def _coffee(minutes: int, *, start: str = "17:10") -> dict:
    return {
        "id": "C", "name": "喝咖啡", "place": "咖啡", "ref": "C",
        "day": 1, "start": start, "duration_min": minutes, "kind": "visit",
        "status": "planned", "locked": False, "reservation": False, "cost_slot": None,
    }


def _seed_route(qa: QaApp, owner: uuid.UUID, trip_id: uuid.UUID, *, legs: dict | None = None, observed_at: datetime | None = None) -> None:
    mapping = dict(DEFAULT_LEGS)
    if legs:
        mapping.update(legs)
    moment = observed_at or NOW
    rows = [
        {
            "origin_ref": a,
            "destination_ref": b,
            "seconds": int(seconds),
            "distance_m": max(10, int(seconds) // 2),
            "observed_at": moment.isoformat(),
            "provider": "fixture",
        }
        for (a, b), seconds in mapping.items()
    ]
    seed_route_fixture(
        qa.app.state.runtime,
        owner,
        trip_id,
        context={
            "origin_ref": "M",
            "origin_label": "博物馆",
            "destination_ref": "R",
            "destination_label": "返程",
            "provider": "fixture",
        },
        candidates=[],
        legs=rows,
    )


@pytest.fixture
def qa():
    previous = CLOCK["now"]
    CLOCK["now"] = NOW
    app = QaApp()
    app.app.state.runtime.clock = lambda: CLOCK["now"]
    try:
        yield app
    finally:
        app.close()
        CLOCK["now"] = previous


def _open_trip(qa: QaApp, *, plan: dict | None = None, legs: dict | None = None, observed_at: datetime | None = None):
    username, password, owner = qa.provision("p52")
    csrf = qa.login(username, password)
    trip = qa.client.post("/api/v1/trips", headers=_h(csrf), json={"title": "行程检查"}).json()["trip_id"]
    seeded = qa.client.post(
        f"/api/v1/trips/{trip}/plan",
        headers=_h(csrf),
        json={"plan": plan or _base_plan()},
    )
    assert seeded.status_code == 200, seeded.text
    _seed_route(qa, owner, uuid.UUID(trip), legs=legs, observed_at=observed_at)
    return csrf, owner, trip


def _propose(qa: QaApp, csrf: str, trip_id: str, goal: dict, *, base_revision: int = 1, key: str | None = None) -> dict:
    response = qa.client.post(
        f"/api/v1/trips/{trip_id}/proposals",
        headers=_h(csrf, key),
        json={"base_revision": base_revision, "goal": goal},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _decide(qa: QaApp, csrf: str, proposal: dict, *, decision: str = "accept", key: str | None = None, revision: int | None = None):
    base_revision = int(proposal["base_revision"] if revision is None else revision)
    return qa.client.post(
        f"/api/v1/proposals/{proposal['proposal_id']}/decisions",
        headers={**_h(csrf, key), "If-Match": f'"{base_revision}"'},
        json={
            "decision": decision,
            "base_revision": int(proposal["base_revision"]),
            "preview_ref": proposal["preview_ref"],
        },
    )


def _changes_by_id(proposal: dict) -> dict[str, dict]:
    return {str(item.get("activity_id")): item for item in (proposal.get("diff") or {}).get("changes") or []}


def _plan_activities(qa: QaApp, csrf: str, trip_id: str) -> dict[str, dict]:
    current = qa.client.get(f"/api/v1/trips/{trip_id}/plan").json()
    return {str(item.get("id")): item for item in (current.get("plan") or {}).get("activities") or []}


def _outbox_commits(qa: QaApp, owner: uuid.UUID) -> int:
    runtime = qa.app.state.runtime
    with runtime.engine.connect() as conn:
        bind_user(conn, owner, runtime.environment)
        return int(
            conn.execute(
                text("SELECT count(*) FROM app.outbox WHERE owner_id = :owner AND topic = 'plan.committed'"),
                {"owner": owner},
            ).scalar_one()
        )


def _last_tool_results(model: ScriptedAgentModel) -> list[dict]:
    rows: list[dict] = []
    for call in model.calls:
        for message in call.get("messages") or []:
            if message.get("role") == "tool":
                import json

                try:
                    rows.append(json.loads(str(message.get("content") or "{}")))
                except json.JSONDecodeError:
                    rows.append({})
    return rows


def test_a01_read_only_check_and_simulated_conflict_do_not_write(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    before = write_counts(qa.app.state.runtime, owner, uuid.UUID(trip))

    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel(
        [
            tool_call("check_itinerary_conflicts", {"day": 1}),
            final_message("今天行程时间检查通过，没有发现硬冲突。"),
            tool_call(
                "check_itinerary_conflicts",
                {
                    "day": 1,
                    "action": "add",
                    "activity_names": ["喝咖啡"],
                    "after_activity_id": "M",
                    "ref": "C",
                    "start": "17:10",
                    "duration_minutes": 25,
                    "policy": "strict",
                },
            ),
            final_message("如果只坐 25 分钟且晚餐不动，会晚 15 分钟，最多能坐 10 分钟。"),
        ]
    )
    qa.app.state.runtime.agent_model = model

    first = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "帮我检查今天会不会太赶", "persona": "gentle", "trip_id": trip},
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body.get("branch") == "unified_agent", first_body
    assert "proposal" not in first_body, first_body
    assert any(step.get("tool") == "check_itinerary_conflicts" for step in first_body.get("tool_trace") or [])

    second = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "17:10 到店坐 25 分钟，晚餐不动来得及吗", "persona": "gentle", "trip_id": trip},
    )
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert "proposal" not in second_body, second_body
    results = _last_tool_results(model)
    blocked = next(item for item in results if item.get("conflicts"))
    conflict = next(item for item in blocked["conflicts"] if item.get("code") == "TRAVEL_GAP_CONFLICT")
    assert conflict.get("short_s") == 900, conflict
    assert any(item.get("kind") == "shorter_duration" and item.get("duration_min") == 10 for item in blocked.get("options") or [])

    after = write_counts(qa.app.state.runtime, owner, uuid.UUID(trip))
    assert after == before


def test_agent_preview_missing_fields_and_reflow_requires_explicit_policy(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel(
        [
            tool_call(
                "preview_itinerary_change",
                {"action": "add", "activity_names": ["喝咖啡"], "after_activity_id": "M", "day": 1, "start": "17:10"},
            ),
            final_message("还需要确认要坐多久，才能计算是否来得及。"),
            tool_call(
                "preview_itinerary_change",
                {
                    "action": "add",
                    "activity_names": ["喝咖啡"],
                    "after_activity_id": "M",
                    "ref": "C",
                    "day": 1,
                    "start": "17:10",
                    "duration_minutes": 25,
                    "policy": "reflow",
                },
            ),
            final_message("已按你允许的联动顺延生成待确认提案。"),
        ]
    )
    qa.app.state.runtime.agent_model = model

    missing = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "17:10 在博物馆后面加个喝咖啡", "persona": "gentle", "trip_id": trip},
    )
    assert missing.status_code == 200, missing.text
    missing_body = missing.json()
    assert "proposal" not in missing_body, missing_body
    assert write_counts(qa.app.state.runtime, owner, uuid.UUID(trip))["proposals"] == 0

    reflow = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "咖啡坐 25 分钟，晚餐和散步可以往后挪", "persona": "gentle", "trip_id": trip},
    )
    assert reflow.status_code == 200, reflow.text
    reflow_body = reflow.json()
    assert reflow_body.get("action") == "plan.propose", reflow_body
    proposal = reflow_body.get("proposal") or {}
    assert proposal.get("proposal_id") and proposal.get("base_revision") == 1, proposal
    assert (reflow_body.get("check") or {}).get("policy") == "reflow", reflow_body.get("check")
    changes = reflow_body.get("changes") or []
    added = next(item for item in changes if item.get("change") == "add")
    assert added["after"]["start"] == "17:10" and added["after"]["end"] == "17:35"
    assert {item["activity_id"] for item in changes if item.get("change") == "reflow"} == {"D", "W"}


def test_a04_a05_a26_strict_option_reflow_confirmation_and_replay(qa):
    csrf, owner, trip = _open_trip(qa)
    strict = _propose(qa, csrf, trip, {"add_activities": [_coffee(25)], "insert_after": "M"})
    assert strict["status"] == "conflict", strict
    assert "TRAVEL_GAP_CONFLICT" in strict["reasons"]
    conflict = next(item for item in strict["timing"]["conflicts"] if item["code"] == "TRAVEL_GAP_CONFLICT")
    assert conflict["short_s"] == 900 and conflict["activity_ids"] == ["C", "D"]
    changes = _changes_by_id(strict)
    assert set(changes) == {"C"} and changes["C"]["change"] == "add"
    options = strict["timing"]["options"]
    assert any(item["kind"] == "reflow" and {row["activity_id"] for row in item["affected"]} == {"D", "W"} for item in options)
    assert any(item["kind"] == "shorter_duration" and item["duration_min"] == 10 for item in options)
    assert len(_plan_activities(qa, csrf, trip)) == 4

    reflow = _propose(qa, csrf, trip, {"add_activities": [_coffee(25)], "insert_after": "M", "policy": "reflow"})
    assert reflow["status"] == "needs_confirmation", reflow
    assert reflow["timing"]["verdict"] == "timing_ok"
    changes = _changes_by_id(reflow)
    assert set(changes) == {"C", "D", "W"}
    assert changes["C"]["after"]["start"] == "17:10" and changes["C"]["after"]["end"] == "17:35"
    assert changes["D"]["change"] == "reflow" and changes["D"]["after"]["start"] == "17:55" and changes["D"]["after"]["end"] == "18:35"
    assert changes["W"]["change"] == "reflow" and changes["W"]["after"]["start"] == "18:50" and changes["W"]["after"]["end"] == "19:20"
    assert "R" not in changes
    assert _outbox_commits(qa, owner) == 0

    confirm_key = "p52-confirm-" + uuid.uuid4().hex
    accepted = _decide(qa, csrf, reflow, key=confirm_key)
    assert accepted.status_code == 200, accepted.text
    assert _outbox_commits(qa, owner) == 1
    plan = _plan_activities(qa, csrf, trip)
    assert plan["C"]["start"] == "17:10" and plan["C"]["end"] == "17:35"
    assert plan["D"]["start"] == "17:55" and plan["D"]["end"] == "18:35"
    assert plan["W"]["start"] == "18:50" and plan["W"]["end"] == "19:20"
    assert plan["R"]["start"] == "20:30"

    replay = _decide(qa, csrf, reflow, key=confirm_key)
    assert replay.status_code == 200, replay.text
    assert replay.json()["revision"] == 2
    assert _outbox_commits(qa, owner) == 1
    plan_after = _plan_activities(qa, csrf, trip)
    assert sum(1 for item in plan_after.values() if item.get("name") == "喝咖啡") == 1


def test_a06_a07_a08_reserved_anchor_resize_and_shift_after(qa):
    csrf, _owner, reserved_trip = _open_trip(qa, plan=_base_plan(dinner_reserved=True))
    blocked = _propose(qa, csrf, reserved_trip, {"add_activities": [_coffee(25)], "insert_after": "M", "policy": "reflow"})
    assert blocked["status"] == "conflict", blocked
    assert blocked["timing"]["verdict"] == "blocked"
    changes = _changes_by_id(blocked)
    assert set(changes) == {"C"}, changes
    assert any(item["code"] == "TRAVEL_GAP_CONFLICT" for item in blocked["timing"]["conflicts"])
    assert not any(item["kind"] == "reflow" for item in blocked["timing"]["options"])

    csrf, _owner, normal_trip = _open_trip(qa)
    resized = _propose(qa, csrf, normal_trip, {"resize": {"activity_id": "D", "duration_min": 60}, "policy": "reflow"})
    assert resized["status"] == "needs_confirmation", resized
    changes = _changes_by_id(resized)
    assert changes["D"]["change"] == "resize"
    assert changes["D"]["after"]["start"] == "17:40" and changes["D"]["after"]["end"] == "18:40"
    assert changes["W"]["change"] == "reflow"
    assert changes["W"]["after"]["start"] == "18:55" and changes["W"]["after"]["end"] == "19:25"

    csrf, _owner, shift_trip = _open_trip(qa)
    shifted = _propose(qa, csrf, shift_trip, {"shift_after": {"activity_id": "D", "delta_min": 30}})
    assert shifted["status"] == "needs_confirmation", shifted
    changes = _changes_by_id(shifted)
    assert set(changes) == {"D", "W"}
    assert changes["D"]["after"]["start"] == "18:10" and changes["D"]["after"]["end"] == "18:50"
    assert changes["W"]["after"]["start"] == "19:15" and changes["W"]["after"]["end"] == "19:45"
    assert "R" not in changes


def test_a09_a10_a11_a12_return_boundaries_and_options(qa):
    csrf, owner, trip = _open_trip(qa)
    exact = _propose(qa, csrf, trip, {"add_activities": [_coffee(60)], "insert_after": "M", "policy": "reflow"})
    assert exact["status"] == "needs_confirmation", exact
    assert _changes_by_id(exact)["W"]["after"]["start"] == "19:25"

    late = _propose(qa, csrf, trip, {"add_activities": [_coffee(61)], "insert_after": "M", "policy": "reflow"})
    assert late["status"] == "conflict", late
    conflict = next(item for item in late["timing"]["conflicts"] if item["code"] == "RETURN_CONFLICT")
    assert conflict["short_s"] == 60 and conflict["latest_start"] == "19:25"
    assert any(item["kind"] == "shorter_duration" and item["duration_min"] == 60 for item in late["timing"]["options"])

    # A11：返程步行多 1 秒，19:25 的方案差 1 秒，最晚整分钟为 19:24。
    _seed_route(qa, owner, uuid.UUID(trip), legs={("W", "R"): 1201}, observed_at=NOW)
    one_second = _propose(qa, csrf, trip, {"add_activities": [_coffee(60)], "insert_after": "M", "policy": "reflow"})
    assert one_second["status"] == "conflict", one_second
    conflict = next(item for item in one_second["timing"]["conflicts"] if item["code"] == "RETURN_CONFLICT")
    assert conflict["short_s"] == 1 and conflict["latest_start"] == "19:24"

    # A12：到站路程变成 30 分钟，最晚散步 19:15，咖啡最多 50 分钟。
    _seed_route(qa, owner, uuid.UUID(trip), legs={("W", "R"): 1800}, observed_at=NOW)
    changed_route = _propose(qa, csrf, trip, {"add_activities": [_coffee(60)], "insert_after": "M", "policy": "reflow"})
    assert changed_route["status"] == "conflict", changed_route
    conflict = next(item for item in changed_route["timing"]["conflicts"] if item["code"] == "RETURN_CONFLICT")
    assert conflict["short_s"] == 600 and conflict["latest_start"] == "19:15"
    assert any(item["kind"] == "shorter_duration" and item["duration_min"] == 50 for item in changed_route["timing"]["options"])


def test_a13_a14_remove_new_edge_missing_and_expired_evidence(qa):
    csrf, owner, trip = _open_trip(qa)
    missing = _propose(qa, csrf, trip, {"remove_activity_ids": ["D"]})
    assert missing["status"] == "incomplete", missing
    assert "ROUTE_UNKNOWN" in missing["reasons"]
    unknown = next(item for item in missing["timing"]["conflicts"] if item["code"] == "ROUTE_UNKNOWN")
    assert unknown["activity_ids"] == ["M", "W"]
    edge = next(item for item in missing["timing"]["unverified_edges"] if item["from_id"] == "M" and item["to_id"] == "W")
    assert edge["reason"]

    _seed_route(qa, owner, uuid.UUID(trip), legs={("M", "W"): 720}, observed_at=NOW)
    bridged = _propose(qa, csrf, trip, {"remove_activity_ids": ["D"]})
    assert bridged["status"] == "needs_confirmation", bridged
    assert bridged["timing"]["verdict"] == "timing_ok"
    assert _changes_by_id(bridged)["D"]["change"] == "remove"
    assert any(item["from_id"] == "M" and item["to_id"] == "W" and item["duration_s"] == 720 for item in bridged["timing"]["evidence"])

    csrf, _owner, expired_trip = _open_trip(qa, observed_at=NOW - timedelta(minutes=30))
    expired = _propose(qa, csrf, expired_trip, {"add_activities": [_coffee(25)], "insert_after": "M", "policy": "reflow"})
    assert expired["status"] == "incomplete", expired
    assert expired["timing"]["verdict"] == "unverified"
    assert all(item["code"] in {"ROUTE_UNKNOWN", "BUFFER_UNKNOWN"} for item in expired["timing"]["conflicts"])
    assert any(item["reason"] == "ROUTE_EXPIRED" for item in expired["timing"]["unverified_edges"])


def test_a24_evidence_expiry_rejects_old_card_and_refresh_changes_options(qa):
    csrf, owner, trip = _open_trip(qa)
    preview = _propose(qa, csrf, trip, {"add_activities": [_coffee(60)], "insert_after": "M", "policy": "reflow"})
    assert preview["status"] == "needs_confirmation", preview
    assert preview["timing"]["evidence_expires_at"]

    CLOCK["now"] = NOW + timedelta(minutes=11)
    _seed_route(qa, owner, uuid.UUID(trip), legs={("W", "R"): 1500}, observed_at=CLOCK["now"])
    stale = _decide(qa, csrf, preview, key="p52-stale-" + uuid.uuid4().hex)
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "EVIDENCE_EXPIRED"

    refreshed = _propose(qa, csrf, trip, {"add_activities": [_coffee(60)], "insert_after": "M", "policy": "reflow"})
    assert refreshed["status"] == "conflict", refreshed
    conflict = next(item for item in refreshed["timing"]["conflicts"] if item["code"] == "RETURN_CONFLICT")
    assert conflict["short_s"] == 300
    assert any(item["kind"] == "shorter_duration" and item["duration_min"] == 55 for item in refreshed["timing"]["options"])
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 1


def test_a16_a18_a21_same_point_buffer_train_and_forged_evidence(qa):
    # A21：目标里伪造 0 秒路程不会改变服务端证据结论。
    csrf, _owner, trip = _open_trip(qa)
    forged = _propose(
        qa,
        csrf,
        trip,
        {
            "add_activities": [_coffee(25)],
            "insert_after": "M",
            "travel_s": 0,
            "duration_s": 0,
            "distance_m": 0,
            "buffer_s": 0,
        },
    )
    assert forged["status"] == "conflict", forged
    assert any(item["code"] == "TRAVEL_GAP_CONFLICT" and item["short_s"] == 900 for item in forged["timing"]["conflicts"])

    # A16：同一已核实进出点可免路程，但提前到站的预留只扣一次，仍会冲突。
    same_plan = {
        "city": "青禾市",
        "party_size": 1,
        "budget_fen": 100000,
        "days": 1,
        "dates": ["2026-12-18"],
        "costs": [],
        "activities": [
            {
                "id": "W", "name": "河岸散步", "place": "河岸", "ref": "X",
                "day": 1, "start": "19:00", "end": "19:15", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
            {
                "id": "R", "name": "返程发车", "place": "河岸", "ref": "X",
                "day": 1, "start": "19:15", "end": "19:15", "kind": "return",
                "status": "confirmed", "locked": True, "reservation": False, "buffer_s": 900,
            },
        ],
    }
    csrf, same_owner, same_trip = _open_trip(qa, plan=same_plan, legs={})
    check = _propose(qa, csrf, same_trip, {"reschedule": {"activity_id": "W", "start": "19:00"}})
    # 无实际变化时是输入错误，不会生成可确认提案；直接读校验器证明同一进出点仍检查预留。
    assert check["status"] in {"incomplete", "conflict"}, check
    from app.agents.planner.itinerary_check import apply_goal_to_plan

    runtime = qa.app.state.runtime
    result = apply_goal_to_plan(
        runtime,
        same_owner,
        uuid.UUID(same_trip),
        same_plan,
        {},
    )
    assert result["verdict"] == "blocked"
    assert any(item["code"] == "RETURN_CONFLICT" and item["short_s"] == 900 for item in result["conflicts"])

    # A18：新增火车固定项时检查前一站到出发站、到达站到下一站。
    train_plan = {
        "city": "青禾市",
        "party_size": 1,
        "budget_fen": 100000,
        "days": 1,
        "dates": ["2026-12-18"],
        "costs": [],
        "activities": [
            {
                "id": "M", "name": "博物馆", "place": "博物馆", "ref": "M",
                "day": 1, "start": "17:20", "end": "17:25", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
            {
                "id": "W", "name": "河岸散步", "place": "河岸", "ref": "W",
                "day": 1, "start": "19:00", "end": "19:30", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
        ],
    }
    csrf, _owner, train_trip = _open_trip(qa, plan=train_plan, legs={("M", "A"): 600, ("B", "W"): 900})
    train_goal = {
        "add_activities": [
            {
                "id": "T", "name": "G41次列车", "place": "青禾站→临江站", "kind": "train",
                "from_station": "青禾站", "to_station": "临江站", "from_ref": "A", "to_ref": "B",
                "day": 1, "start": "17:30", "end": "18:10",
                "status": "planned", "locked": False, "reservation": False,
            }
        ]
    }
    train = _propose(qa, csrf, train_trip, train_goal)
    assert train["status"] == "conflict", train
    conflict = next(item for item in train["timing"]["conflicts"] if item["code"] == "TRAVEL_GAP_CONFLICT")
    assert conflict["activity_ids"] == ["M", "T"]
    assert conflict["short_s"] == 1200


def _two_day_plan(extra_day1: list[dict] | None = None) -> dict:
    activities = [
        {
            "id": "M", "name": "博物馆", "place": "博物馆", "ref": "M",
            "day": 1, "start": "16:00", "end": "17:00", "kind": "visit",
            "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
        },
        {
            "id": "D", "name": "晚餐", "place": "晚餐", "ref": "D",
            "day": 1, "start": "17:40", "end": "18:20", "kind": "visit",
            "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
        },
        {
            "id": "W", "name": "河岸散步", "place": "河岸", "ref": "W",
            "day": 1, "start": "18:45", "end": "19:15", "kind": "visit",
            "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
        },
        {
            "id": "A", "name": "晨间古镇", "place": "古镇", "ref": "A",
            "day": 2, "start": "09:00", "end": "10:00", "kind": "visit",
            "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
        },
        {
            "id": "B", "name": "茶馆", "place": "茶馆", "ref": "B",
            "day": 2, "start": "10:30", "end": "11:00", "kind": "visit",
            "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
        },
    ]
    if extra_day1:
        activities.extend(extra_day1)
    return {
        "city": "青禾市",
        "party_size": 1,
        "budget_fen": 100000,
        "days": 2,
        "dates": ["2026-12-18", "2026-12-19"],
        "costs": [],
        "activities": activities,
    }


def test_a19_hotel_lodging_stay_is_separate_and_checkin_action_checked(qa, monkeypatch):
    plan = {
        "city": "青禾市",
        "party_size": 1,
        "budget_fen": 100000,
        "days": 2,
        "dates": ["2026-12-18", "2026-12-19"],
        "costs": [],
        "activities": [
            {
                "id": "H", "name": "青禾酒店", "place": "青禾酒店", "ref": "H", "kind": "lodging",
                "day": 1, "start": "15:00", "end": "11:00", "end_day": 2,
                "check_in": "2026-12-18", "check_out": "2026-12-19",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
            {
                "id": "D", "name": "晚餐", "place": "晚餐", "ref": "D",
                "day": 1, "start": "18:00", "end": "19:00", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
            {
                "id": "A", "name": "晨间古镇", "place": "古镇", "ref": "A",
                "day": 2, "start": "09:00", "end": "10:00", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
            {
                "id": "B", "name": "茶馆", "place": "茶馆", "ref": "B",
                "day": 2, "start": "10:30", "end": "11:00", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
        ],
    }
    csrf, owner, trip = _open_trip(
        qa,
        plan=plan,
        legs={("H", "D"): 600, ("D", "C"): 600, ("C", "A"): 600, ("D", "A"): 600, ("A", "B"): 600},
    )
    preview = _propose(
        qa,
        csrf,
        trip,
        {
            "add_activities": [
                {
                    "id": "C", "name": "夜游集市", "place": "集市", "ref": "C",
                    "day": 1, "start": "20:00", "duration_min": 30, "kind": "visit",
                    "status": "planned", "locked": False, "reservation": False,
                }
            ],
            "insert_after": "D",
        },
    )
    assert preview["status"] == "needs_confirmation", preview
    assert preview["timing"]["verdict"] == "timing_ok"
    stays = preview["timing"].get("lodging_stays") or []
    assert len(stays) == 1, stays
    assert stays[0]["activity_id"] == "H"
    assert stays[0]["check_in_day"] == 1 and stays[0]["check_in"] == "15:00"
    assert stays[0]["check_out_day"] == 2 and stays[0]["check_out"] == "11:00"
    assert stays[0]["nights"] == 1

    # 实际入住动作单独按持续时间检查：声明入住需要 60 分钟时，15:30 的晚餐会与入住动作重叠。
    overlap_plan = dict(plan)
    overlap_plan["activities"] = [dict(item) for item in plan["activities"]]
    overlap_plan["activities"][0]["checkin_duration_min"] = 60
    overlap_plan["activities"][1]["start"] = "15:30"
    overlap_plan["activities"][1]["end"] = "16:30"
    csrf2, owner2, trip2 = _open_trip(
        qa,
        plan=overlap_plan,
        legs={("H", "D"): 600, ("D", "A"): 600, ("A", "B"): 600},
    )
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel(
        [
            tool_call("check_itinerary_conflicts", {"day": 1}),
            final_message("入住动作和晚餐时间重叠，需要调整。"),
        ]
    )
    qa.app.state.runtime.agent_model = model
    response = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf2),
        json={"text": "帮我检查第一天的行程", "persona": "gentle", "trip_id": trip2},
    )
    assert response.status_code == 200, response.text
    results = _last_tool_results(model)
    checked = next(item for item in results if item.get("conflicts"))
    overlap = next(item for item in checked["conflicts"] if item.get("code") == "TIME_OVERLAP")
    assert overlap["activity_ids"] == ["H", "D"], overlap


def test_a20_reschedule_to_next_day_and_shift_cross_midnight(qa):
    legs = {
        ("M", "D"): 1200,
        ("D", "W"): 900,
        ("W", "A"): 600,
        ("A", "B"): 600,
        ("D", "A"): 600,
        ("B", "W"): 600,
    }
    csrf, owner, trip = _open_trip(qa, plan=_two_day_plan(), legs=legs)
    moved = _propose(
        qa,
        csrf,
        trip,
        {"reschedule": {"activity_id": "W", "day": 2, "start": "14:00"}, "policy": "strict"},
    )
    assert moved["status"] == "needs_confirmation", moved
    assert moved["timing"]["verdict"] == "timing_ok"
    change = _changes_by_id(moved)["W"]
    assert change["change"] == "reschedule"
    assert change["before"]["day"] == 1
    assert change["after"]["day"] == 2 and change["after"]["start"] == "14:00" and change["after"]["end"] == "14:30"
    accepted = _decide(qa, csrf, moved, key="p52-a20-move-" + uuid.uuid4().hex)
    assert accepted.status_code == 200, accepted.text
    saved = _plan_activities(qa, csrf, trip)["W"]
    assert saved["day"] == 2 and saved["start"] == "14:00"

    # 整段顺延越过午夜：晚餐和散步迁到次日，两天及跨日连接一起重算。
    csrf2, _owner2, trip2 = _open_trip(qa, plan=_two_day_plan(), legs=legs)
    shifted = _propose(
        qa,
        csrf2,
        trip2,
        {"shift_after": {"activity_id": "D", "delta_min": 420}, "policy": "strict"},
    )
    assert shifted["status"] == "needs_confirmation", shifted
    assert shifted["timing"]["verdict"] == "timing_ok"
    changes = _changes_by_id(shifted)
    assert changes["D"]["after"]["day"] == 2 and changes["D"]["after"]["start"] == "00:40" and changes["D"]["after"]["end"] == "01:20"
    assert changes["W"]["after"]["day"] == 2 and changes["W"]["after"]["start"] == "01:45" and changes["W"]["after"]["end"] == "02:15"
    current = qa.client.get(f"/api/v1/trips/{trip2}/plan").json()
    by_id = {item["id"]: item for item in current["plan"]["activities"]}
    assert by_id["D"]["day"] == 1 and by_id["D"]["start"] == "17:40"


def test_a20_reflow_pushes_downstream_across_midnight_and_rechecks_boundary(qa):
    plan = _two_day_plan(
        extra_day1=[
            {
                "id": "W2", "name": "深夜散步", "place": "河岸", "ref": "W",
                "day": 1, "start": "23:30", "end": "23:50", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            }
        ]
    )
    # 用深夜散步替换默认的晚间散步，保留清晰的跨午夜边界。
    plan["activities"] = [item for item in plan["activities"] if not (item["id"] == "W" and item["day"] == 1)]
    plan["activities"] = [
        {**item, "id": "W"} if item["id"] == "W2" else item
        for item in plan["activities"]
    ]
    legs = {
        ("M", "D"): 1200,
        ("D", "C"): 600,
        ("C", "W"): 2400,
        ("W", "A"): 600,
        ("D", "W"): 900,
        ("A", "B"): 600,
    }
    csrf, owner, trip = _open_trip(qa, plan=plan, legs=legs)
    preview = _propose(
        qa,
        csrf,
        trip,
        {
            "add_activities": [
                {
                    "id": "C", "name": "深夜咖啡", "place": "咖啡", "ref": "C",
                    "day": 1, "start": "23:00", "duration_min": 30, "kind": "visit",
                    "status": "planned", "locked": False, "reservation": False,
                }
            ],
            "insert_after": "D",
            "policy": "reflow",
        },
    )
    assert preview["status"] == "needs_confirmation", preview
    assert preview["timing"]["verdict"] == "timing_ok"
    changes = _changes_by_id(preview)
    assert changes["C"]["change"] == "add"
    assert changes["W"]["change"] == "reflow"
    assert changes["W"]["before"]["day"] == 1
    assert changes["W"]["after"]["day"] == 2
    assert changes["W"]["after"]["start"] == "00:10" and changes["W"]["after"]["end"] == "00:30"


def test_a20_cross_day_boundary_conflict_blocks_and_keeps_original(qa):
    plan = _two_day_plan()
    by_id = {item["id"]: item for item in plan["activities"]}
    by_id["W"]["start"] = "23:30"
    by_id["W"]["end"] = "23:50"
    legs = {("M", "D"): 1200, ("D", "W"): 900, ("W", "A"): 1200, ("A", "B"): 600}
    csrf, owner, trip = _open_trip(qa, plan=plan, legs=legs)
    blocked = _propose(
        qa,
        csrf,
        trip,
        {"reschedule": {"activity_id": "A", "day": 2, "start": "00:05"}, "policy": "strict"},
    )
    assert blocked["status"] == "conflict", blocked
    conflict = next(item for item in blocked["timing"]["conflicts"] if item["code"] == "TRAVEL_GAP_CONFLICT")
    assert conflict["activity_ids"] == ["W", "A"]
    assert conflict["day"] == 2
    assert conflict["short_s"] == 300
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    saved = {item["id"]: item for item in current["plan"]["activities"]}
    assert saved["A"]["day"] == 2 and saved["A"]["start"] == "09:00"
    assert current["revision"] == 1


def test_confirm_auto_refreshes_expired_evidence_and_rejects_changed_preview(qa):
    # 1) 证据过期后刷新，路程耗时未变且候选不变：自动复验通过并提交。
    csrf, owner, trip = _open_trip(qa)
    preview = _propose(qa, csrf, trip, {"add_activities": [_coffee(25)], "insert_after": "M", "policy": "reflow"})
    assert preview["status"] == "needs_confirmation", preview
    CLOCK["now"] = NOW + timedelta(minutes=11)
    _seed_route(qa, owner, uuid.UUID(trip), observed_at=CLOCK["now"])
    accepted = _decide(qa, csrf, preview, key="p52-refresh-ok-" + uuid.uuid4().hex)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["revision"] == 2

    # 2) 证据过期后刷新发现路程变长使原候选不可行：撤销旧提案并返回新选项。
    CLOCK["now"] = NOW
    csrf2, owner2, trip2 = _open_trip(qa)
    preview2 = _propose(qa, csrf2, trip2, {"add_activities": [_coffee(60)], "insert_after": "M", "policy": "reflow"})
    assert preview2["status"] == "needs_confirmation", preview2
    CLOCK["now"] = NOW + timedelta(minutes=11)
    _seed_route(qa, owner2, uuid.UUID(trip2), legs={("W", "R"): 1500}, observed_at=CLOCK["now"])
    rejected = _decide(qa, csrf2, preview2, key="p52-refresh-bad-" + uuid.uuid4().hex)
    assert rejected.status_code == 409, rejected.text
    error = rejected.json()["error"]
    assert error["code"] == "EVIDENCE_EXPIRED"
    assert error["details"]["verdict"] == "blocked"
    assert any(item["kind"] == "shorter_duration" and item["duration_min"] == 55 for item in error["details"]["options"])
    old = qa.client.get(f"/api/v1/proposals/{preview2['proposal_id']}").json()
    assert old["status"] == "conflict"
    retry = _decide(qa, csrf2, preview2, revision=1)
    assert retry.status_code == 409 and retry.json()["error"]["code"] == "PROPOSAL_CLOSED"

    # 3) 证据过期后刷新仍可行但关键约束/候选变化：要求重新预览。
    CLOCK["now"] = NOW
    csrf3, owner3, trip3 = _open_trip(qa)
    preview3 = _propose(qa, csrf3, trip3, {"add_activities": [_coffee(25)], "insert_after": "M", "policy": "reflow"})
    assert preview3["status"] == "needs_confirmation", preview3
    CLOCK["now"] = NOW + timedelta(minutes=11)
    _seed_route(qa, owner3, uuid.UUID(trip3), legs={("C", "D"): 1800}, observed_at=CLOCK["now"])
    changed = _decide(qa, csrf3, preview3, key="p52-refresh-changed-" + uuid.uuid4().hex)
    assert changed.status_code == 409, changed.text
    error3 = changed.json()["error"]
    assert error3["code"] == "EVIDENCE_REFRESHED"
    assert error3["details"]["verdict"] == "timing_ok"
    assert error3["details"]["candidate_changed"] or error3["details"]["evidence_changed"]
    old3 = qa.client.get(f"/api/v1/proposals/{preview3['proposal_id']}").json()
    assert old3["status"] != "needs_confirmation"


def test_a15_same_name_unverified_points_are_not_same_and_distance_asks(qa, monkeypatch):
    plan = {
        "city": "青禾市",
        "party_size": 1,
        "budget_fen": 100000,
        "days": 1,
        "dates": ["2026-12-18"],
        "costs": [],
        "activities": [
            {
                "id": "X", "name": "咖啡店", "place": "咖啡店",
                "day": 1, "start": "16:00", "end": "16:30", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
            {
                "id": "Y", "name": "咖啡店", "place": "咖啡店",
                "day": 1, "start": "17:00", "end": "17:30", "kind": "visit",
                "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
            },
        ],
    }
    csrf, _owner, trip = _open_trip(qa, plan=plan, legs={})
    preview = _propose(qa, csrf, trip, {"reschedule": {"activity_id": "Y", "start": "17:10"}, "policy": "strict"})
    assert preview["status"] == "incomplete", preview
    assert preview["timing"]["verdict"] == "unverified"
    conflict = next(item for item in preview["timing"]["conflicts"] if item["code"] == "ROUTE_UNKNOWN")
    assert conflict["activity_ids"] == ["X", "Y"], conflict
    assert not any(item.get("verified_same_point") for item in preview["timing"]["evidence"])
    assert any(edge.get("from_id") == "X" and edge.get("to_id") == "Y" and edge.get("reason") for edge in preview["timing"]["unverified_edges"])
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1

    # 同名地点不能自动挑第一个：查询距离时必须先澄清。
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel(
        [
            tool_call("get_distance", {"origin": "咖啡店", "destination": "博物馆"}),
            final_message("行程里有两个同名咖啡店，请先说明是哪一家。"),
        ]
    )
    qa.app.state.runtime.agent_model = model
    response = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "查一下咖啡店到博物馆的距离", "persona": "gentle", "trip_id": trip},
    )
    assert response.status_code == 200, response.text
    results = _last_tool_results(model)
    assert any("多个同名地点" in str(item.get("text") or "") for item in results), results


def test_a17_strict_and_no_shift_instruction_never_reflow_downstream(qa, monkeypatch):
    csrf, _owner, trip = _open_trip(qa)
    strict = _propose(qa, csrf, trip, {"add_activities": [_coffee(25)], "insert_after": "M", "policy": "strict"})
    assert strict["status"] == "conflict", strict
    assert strict["timing"]["policy"] == "strict"
    assert any(item["code"] == "TRAVEL_GAP_CONFLICT" for item in strict["timing"]["conflicts"])
    moved = [item for item in strict["diff"]["changes"] if item["activity_id"] in {"D", "W"}]
    assert all(item["before"] == item["after"] for item in moved), moved

    # 即使模型误传 reflow，只要用户明确说“其他别动/别顺延”，服务端也必须保持 strict。
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel(
        [
            tool_call(
                "preview_itinerary_change",
                {
                    "action": "add",
                    "activity_names": ["喝咖啡"],
                    "after_activity_id": "M",
                    "ref": "C",
                    "day": 1,
                    "start": "17:10",
                    "duration_minutes": 25,
                    "policy": "reflow",
                },
            ),
            final_message("这次加咖啡会和晚餐冲突，后面没有动。"),
        ]
    )
    qa.app.state.runtime.agent_model = model
    response = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "在博物馆后面加25分钟喝咖啡，其他别动，后面别顺延", "persona": "gentle", "trip_id": trip},
    )
    assert response.status_code == 200, response.text
    results = _last_tool_results(model)
    preview_result = next(item for item in results if item.get("verdict") in {"blocked", "timing_ok"} and "conflicts" in item)
    assert preview_result.get("policy") == "strict", preview_result
    assert any(item["code"] == "TRAVEL_GAP_CONFLICT" for item in preview_result.get("conflicts") or [])
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1


def test_a22_direct_api_and_agent_preview_share_same_infeasible_check(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    direct = _propose(qa, csrf, trip, {"add_activities": [_coffee(25)], "insert_after": "M", "policy": "strict"})
    assert direct["status"] == "conflict", direct
    direct_codes = {item["code"] for item in direct["timing"]["conflicts"]}
    assert "TRAVEL_GAP_CONFLICT" in direct_codes

    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel(
        [
            tool_call(
                "preview_itinerary_change",
                {
                    "action": "add",
                    "activity_names": ["喝咖啡"],
                    "after_activity_id": "M",
                    "ref": "C",
                    "day": 1,
                    "start": "17:10",
                    "duration_minutes": 25,
                    "policy": "strict",
                },
            ),
            final_message("这次加咖啡会来不及，不能提交。"),
        ]
    )
    qa.app.state.runtime.agent_model = model
    response = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "在博物馆后面加25分钟喝咖啡，后面别动", "persona": "gentle", "trip_id": trip},
    )
    assert response.status_code == 200, response.text
    results = _last_tool_results(model)
    agent_result = next(item for item in results if "conflicts" in item)
    agent_codes = {item["code"] for item in agent_result.get("conflicts") or []}
    assert agent_result.get("verdict") == "blocked"
    assert "TRAVEL_GAP_CONFLICT" in agent_codes
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 1
    assert "C" not in {item["id"] for item in current["plan"]["activities"]}
    assert _outbox_commits(qa, owner) == 0


def test_a23_stale_base_revision_commit_conflicts_without_merge(qa):
    csrf, owner, trip = _open_trip(qa)
    stale = _propose(qa, csrf, trip, {"add_activities": [_coffee(25)], "insert_after": "M", "policy": "reflow"})
    assert stale["status"] == "needs_confirmation", stale
    newer = _propose(qa, csrf, trip, {"resize": {"activity_id": "D", "duration_min": 30}, "policy": "strict"})
    assert newer["status"] == "needs_confirmation", newer
    committed = _decide(qa, csrf, newer, key="p52-a23-new-" + uuid.uuid4().hex)
    assert committed.status_code == 200, committed.text
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 2

    conflict = _decide(qa, csrf, stale, key="p52-a23-stale-" + uuid.uuid4().hex)
    assert conflict.status_code in {409, 412}, conflict.text
    assert conflict.json()["error"]["code"] in {"VERSION_CONFLICT", "PRECONDITION"}
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 2
    by_id = {item["id"]: item for item in current["plan"]["activities"]}
    assert "C" not in by_id and by_id["D"]["end"] == "18:10"
    assert _outbox_commits(qa, owner) == 1


def test_a25_reject_keeps_formal_plan_and_unrelated_journal_card(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    runtime = qa.app.state.runtime
    from app.services.pending_cards import merge_pending, read_pending

    trip_uuid = uuid.UUID(trip)
    assert merge_pending(
        runtime,
        owner,
        trip_uuid,
        {},
        {"journal_card": {"card_id": "journal-unrelated", "summary": "手账待确认", "status": "pending"}},
    )
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel(
        [
            tool_call(
                "preview_itinerary_change",
                {
                    "action": "add",
                    "activity_names": ["喝咖啡"],
                    "after_activity_id": "M",
                    "ref": "C",
                    "day": 1,
                    "start": "17:10",
                    "duration_minutes": 25,
                    "policy": "reflow",
                },
            ),
            final_message("已生成待确认提案，回复确认后生效。"),
        ]
    )
    runtime.agent_model = model
    proposed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "在博物馆后面加25分钟喝咖啡，可以顺延后面", "persona": "gentle", "trip_id": trip},
    )
    assert proposed.status_code == 200, proposed.text
    pending = read_pending(runtime, owner, trip_uuid)
    assert pending.get("proposal") and pending.get("journal_card")
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1

    rejected = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "算了", "persona": "gentle", "trip_id": trip},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json().get("action") == "plan.dismiss"
    after = read_pending(runtime, owner, trip_uuid)
    assert "proposal" not in after
    assert after.get("journal_card", {}).get("card_id") == "journal-unrelated"
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 1
    assert "C" not in {item["id"] for item in current["plan"]["activities"]}
    assert _outbox_commits(qa, owner) == 0


def test_multimodal_route_modes_and_explicit_transit_lookup(qa, monkeypatch):
    plan = _base_plan()
    by_id = {item["id"]: item for item in plan["activities"]}
    by_id["D"]["mode_in"] = "drive"
    by_id["W"]["mode_in"] = "transit"
    by_id["R"]["mode_in"] = "bike"
    csrf, _owner, trip = _open_trip(qa, plan=plan)
    preview = _propose(qa, csrf, trip, {"resize": {"activity_id": "D", "duration_min": 30}, "policy": "strict"})
    assert preview["status"] == "needs_confirmation", preview
    assert preview["timing"]["verdict"] == "timing_ok"
    evidence = preview["timing"]["evidence"]
    modes = {item.get("mode") for item in evidence}
    assert {"drive", "transit", "bike"} <= modes, evidence
    assert all(item.get("mode") != "walk" for item in evidence)
    calls = qa.app.state.runtime.upstream_calls
    assert calls.get("driving", 0) >= 1
    assert calls.get("transit", 0) >= 1
    assert calls.get("bicycling", 0) >= 1
    assert calls.get("walking", 0) == 0

    # Agent 工具也能显式查公交/地铁耗时，并返回对应方式。
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel(
        [
            tool_call("get_distance", {"origin_ref": "place_a", "destination_ref": "station_b", "mode": "transit"}),
            final_message("已查到公共交通耗时。"),
        ]
    )
    qa.app.state.runtime.agent_model = model
    response = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "查一下博物馆到晚餐坐公交要多久", "persona": "gentle", "trip_id": trip},
    )
    assert response.status_code == 200, response.text
    results = _last_tool_results(model)
    transit = next(item for item in results if item.get("mode") == "transit")
    assert transit.get("status") == "ok"
    assert "公共交通" in str(transit.get("text") or "")

    # 不支持的交通方式不能悄悄按步行处理。
    bad_plan = _base_plan()
    bad_by_id = {item["id"]: item for item in bad_plan["activities"]}
    bad_by_id["D"]["mode_in"] = "teleport"
    csrf2, _owner2, trip2 = _open_trip(qa, plan=bad_plan)
    blocked = _propose(qa, csrf2, trip2, {"resize": {"activity_id": "D", "duration_min": 30}, "policy": "strict"})
    assert blocked["status"] == "incomplete", blocked
    assert blocked["timing"]["verdict"] == "unverified"
    assert any(edge.get("reason") == "MODE_UNSUPPORTED" for edge in blocked["timing"]["unverified_edges"])
    assert qa.client.get(f"/api/v1/trips/{trip2}/plan").json()["revision"] == 1


def test_batch_multi_action_transaction_and_agent_batch_preview(qa, monkeypatch):
    plan = _base_plan()
    plan["activities"].insert(
        3,
        {
            "id": "S", "name": "纪念品店", "place": "纪念品店", "ref": "S",
            "day": 1, "start": "19:30", "end": "19:40", "kind": "visit",
            "status": "planned", "locked": False, "reservation": False, "buffer_s": 0,
        },
    )
    legs = {("W", "S"): 600, ("S", "R"): 600, ("C", "C2"): 600, ("C2", "D"): 1200}
    csrf, owner, trip = _open_trip(qa, plan=plan, legs=legs)
    goal = {
        "policy": "strict",
        "actions": [
            {"action": "add", "activity": _coffee(10, start="17:10"), "after_activity_id": "M"},
            {
                "action": "add",
                "activity": {
                    "id": "C2", "name": "买甜点", "place": "甜点", "ref": "C2",
                    "day": 1, "start": "17:30", "duration_min": 10, "kind": "visit",
                    "status": "planned", "locked": False, "reservation": False,
                },
                "after_activity_id": "C",
            },
            {"action": "remove", "activity_id": "S"},
            {"action": "resize", "activity_id": "D", "duration_min": 30},
            {"action": "reschedule", "activity_id": "D", "start": "18:00"},
            {"action": "reschedule", "activity_id": "W", "start": "18:50"},
        ],
    }
    preview = _propose(qa, csrf, trip, goal)
    assert preview["status"] == "needs_confirmation", preview
    assert preview["timing"]["verdict"] == "timing_ok"
    changes = _changes_by_id(preview)
    assert changes["C"]["change"] == "add" and changes["C2"]["change"] == "add"
    assert changes["S"]["change"] == "remove" and changes["S"]["after"] is None
    assert changes["D"]["after"]["start"] == "18:00" and changes["D"]["after"]["end"] == "18:30"
    assert changes["W"]["after"]["start"] == "18:50"
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1
    accepted = _decide(qa, csrf, preview, key="p52-batch-" + uuid.uuid4().hex)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["revision"] == 2
    saved = _plan_activities(qa, csrf, trip)
    assert {"C", "C2"}.issubset(saved) and "S" not in saved
    assert saved["D"]["start"] == "18:00" and saved["D"]["end"] == "18:30"
    assert saved["W"]["start"] == "18:50"
    assert _outbox_commits(qa, owner) == 1

    # Agent 工具 action=batch 也生成单张原子提案，不直接写正式计划。
    csrf2, owner2, trip2 = _open_trip(qa)
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel(
        [
            tool_call(
                "preview_itinerary_change",
                {
                    "action": "batch",
                    "policy": "strict",
                    "batch_changes": [
                        {"action": "resize", "activity_id": "D", "duration_min": 30},
                        {"action": "reschedule", "activity_id": "W", "start": "18:50"},
                    ],
                },
            ),
            final_message("已生成批量修改待确认提案。"),
        ]
    )
    qa.app.state.runtime.agent_model = model
    response = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf2),
        json={"text": "把晚餐改到30分钟，河岸散步改到18:50", "persona": "gentle", "trip_id": trip2},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("needs_confirm") is True
    proposal = body.get("proposal") or {}
    assert proposal.get("proposal_id")
    assert qa.client.get(f"/api/v1/trips/{trip2}/plan").json()["revision"] == 1
    assert _outbox_commits(qa, owner2) == 0


def test_option_adoption_from_conflict_card_creates_proposal_and_applies(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    runtime = qa.app.state.runtime
    from app.services.pending_cards import read_pending

    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel(
        [
            tool_call(
                "preview_itinerary_change",
                {
                    "action": "add",
                    "activity_names": ["喝咖啡"],
                    "after_activity_id": "M",
                    "ref": "C",
                    "day": 1,
                    "start": "17:10",
                    "duration_minutes": 25,
                    "policy": "strict",
                },
            ),
            final_message("这次变更有冲突，但可以选一个备选方案。"),
        ]
    )
    runtime.agent_model = model
    conflict = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "在博物馆后面加25分钟喝咖啡，其他别动", "persona": "gentle", "trip_id": trip},
    )
    assert conflict.status_code == 200, conflict.text
    pending = read_pending(runtime, owner, uuid.UUID(trip))
    packet = pending.get("itinerary_options")
    assert isinstance(packet, dict) and packet.get("options")
    options = packet["options"]
    reflow_index = next(index for index, item in enumerate(options, start=1) if item.get("kind") == "reflow")
    assert all(item.get("option_id") for item in options)
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1

    selected = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": f"选第{reflow_index}个方案", "persona": "gentle", "trip_id": trip},
    )
    assert selected.status_code == 200, selected.text
    body = selected.json()
    assert body.get("needs_confirm") is True
    assert (body.get("proposal") or {}).get("proposal_id")
    after_select = read_pending(runtime, owner, uuid.UUID(trip))
    assert after_select.get("proposal") and "itinerary_options" not in after_select
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1

    confirmed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "确认", "persona": "gentle", "trip_id": trip},
    )
    assert confirmed.status_code == 200, confirmed.text
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 2
    saved = {item["id"]: item for item in current["plan"]["activities"]}
    coffee = next(item for item in current["plan"]["activities"] if item.get("ref") == "C")
    assert coffee["start"] == "17:10" and coffee["end"] == "17:35"
    assert saved["D"]["start"] == "17:55" and saved["W"]["start"] == "18:50"


def test_select_itinerary_option_tool_applies_shorter_duration_option(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    runtime = qa.app.state.runtime
    from app.services.pending_cards import read_pending

    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    runtime.agent_model = ScriptedAgentModel(
        [
            tool_call(
                "preview_itinerary_change",
                {
                    "action": "add",
                    "activity_names": ["喝咖啡"],
                    "after_activity_id": "M",
                    "ref": "C",
                    "day": 1,
                    "start": "17:10",
                    "duration_minutes": 25,
                    "policy": "strict",
                },
            ),
            final_message("有冲突，可选缩短时长。"),
        ]
    )
    conflict = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "在博物馆后面加25分钟喝咖啡，其他别动", "persona": "gentle", "trip_id": trip},
    )
    assert conflict.status_code == 200, conflict.text
    assert read_pending(runtime, owner, uuid.UUID(trip)).get("itinerary_options")

    runtime.agent_model = ScriptedAgentModel(
        [
            tool_call("select_itinerary_option", {"kind": "shorter_duration"}),
            final_message("已按缩短时长的方案生成待确认提案。"),
        ]
    )
    selected = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "那就用缩短时长的那个备选方案", "persona": "gentle", "trip_id": trip},
    )
    assert selected.status_code == 200, selected.text
    proposal = read_pending(runtime, owner, uuid.UUID(trip)).get("proposal")
    assert proposal and proposal.get("proposal_id")
    changes = {item["activity_id"]: item for item in (proposal.get("diff") or {}).get("changes") or []}
    coffee = next(item for item in changes.values() if item.get("name") == "喝咖啡")
    assert coffee["after"]["start"] == "17:10" and coffee["after"]["end"] == "17:20"
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1
    accepted = _decide(qa, csrf, proposal, key="p52-opt-tool-" + uuid.uuid4().hex)
    assert accepted.status_code == 200, accepted.text
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 2
    saved = {item["id"]: item for item in current["plan"]["activities"]}
    coffee_saved = next(item for item in current["plan"]["activities"] if item.get("ref") == "C")
    assert coffee_saved["end"] == "17:20"
    assert saved["D"]["start"] == "17:40" and saved["W"]["start"] == "18:45"


def test_confirm_after_recommendations_adds_them_to_itinerary(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    _seed_route(qa, owner, uuid.UUID(trip), legs={("Q", "H"): 900, ("H", "M"): 600})
    runtime = qa.app.state.runtime
    from app.services.pending_cards import read_pending
    from app.services.trip_chat import _save_suggestions

    _save_suggestions(
        runtime,
        owner,
        uuid.UUID(trip),
        [
            {"name": "青果巷", "place": "青果巷", "day": 1, "start": "11:00", "end": "12:00", "ref": "Q"},
            {"name": "红梅公园", "place": "红梅公园", "day": 1, "start": "13:00", "end": "14:00", "ref": "H"},
        ],
    )
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel([final_message("好的，收到。")])
    runtime.agent_model = model
    confirmed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "确认", "persona": "gentle", "trip_id": trip},
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body.get("action") == "plan.accept", body
    assert body.get("branch") == "unified_shortcut", body
    assert not model.calls, "高确定确认不应消耗模型调用"
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 2
    names = {item.get("name") for item in current["plan"]["activities"]}
    assert {"青果巷", "红梅公园"} <= names
    pending = read_pending(runtime, owner, uuid.UUID(trip))
    assert not pending.get("suggested")
    assert not pending.get("proposal")


def test_all_add_button_like_text_creates_proposal_for_pending_recommendations(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    _seed_route(qa, owner, uuid.UUID(trip), legs={("Q", "H"): 900, ("H", "M"): 600})
    runtime = qa.app.state.runtime
    from app.services.pending_cards import read_pending
    from app.services.trip_chat import _save_suggestions

    _save_suggestions(
        runtime,
        owner,
        uuid.UUID(trip),
        [
            {"name": "青果巷", "place": "青果巷", "day": 1, "start": "11:00", "end": "12:00", "ref": "Q"},
            {"name": "红梅公园", "place": "红梅公园", "day": 1, "start": "13:00", "end": "14:00", "ref": "H"},
        ],
    )
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel([final_message("好的，收到。")])
    runtime.agent_model = model
    proposed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "加上青果巷和红梅公园", "persona": "gentle", "trip_id": trip},
    )
    assert proposed.status_code == 200, proposed.text
    body = proposed.json()
    assert body.get("action") == "plan.propose", body
    assert body.get("branch") == "unified_shortcut", body
    assert (body.get("proposal") or {}).get("proposal_id")
    assert not model.calls
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1
    assert read_pending(runtime, owner, uuid.UUID(trip)).get("proposal")

    confirmed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "确认", "persona": "gentle", "trip_id": trip},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json().get("action") == "plan.accept", confirmed.text
    assert not model.calls
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 2
    names = {item.get("name") for item in current["plan"]["activities"]}
    assert {"青果巷", "红梅公园"} <= names


def test_confirm_after_recommendations_without_end_time_uses_default_duration(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    _seed_route(qa, owner, uuid.UUID(trip), legs={("Q", "H"): 900, ("H", "M"): 600})
    runtime = qa.app.state.runtime
    from app.services.trip_chat import _save_suggestions

    _save_suggestions(
        runtime,
        owner,
        uuid.UUID(trip),
        [
            {"name": "青果巷", "place": "青果巷", "day": 1, "start": "11:00", "end": "11:00", "ref": "Q"},
            {"name": "红梅公园", "place": "红梅公园", "day": 1, "start": "13:00", "end": "13:00", "ref": "H"},
        ],
    )
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel([final_message("好的，收到。")])
    runtime.agent_model = model
    confirmed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "确认", "persona": "gentle", "trip_id": trip},
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body.get("action") == "plan.accept", body
    assert "NEEDS_DURATION" not in str(body)
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 2
    added = {item.get("name"): item for item in current["plan"]["activities"]}
    assert added["青果巷"]["start"] == "11:00"
    assert added["青果巷"]["end"] == "12:30"
    assert added["红梅公园"]["start"] == "13:00"
    assert added["红梅公园"]["end"] == "14:30"


def test_structured_suggestion_selection_adds_only_selected_spots(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    _seed_route(qa, owner, uuid.UUID(trip), legs={("Q", "M"): 600, ("H", "M"): 900, ("Q", "H"): 900})
    runtime = qa.app.state.runtime
    from app.services.trip_chat import _save_suggestions

    _save_suggestions(
        runtime,
        owner,
        uuid.UUID(trip),
        [
            {"name": "青果巷", "place": "青果巷", "day": 1, "start": "11:00", "end": "12:30", "ref": "Q"},
            {"name": "红梅公园", "place": "红梅公园", "day": 1, "start": "13:00", "end": "14:30", "ref": "H"},
        ],
    )
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel([final_message("好的，收到。")])
    runtime.agent_model = model

    empty = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={
            "text": "加入所选",
            "persona": "gentle",
            "trip_id": trip,
            "direct_action": {"action": "add_suggestions", "params": {"names": []}},
        },
    )
    assert empty.status_code == 200, empty.text
    assert empty.json().get("action") == "reply", empty.text
    assert "勾选" in empty.json().get("text", "")
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1

    proposed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={
            "text": "加上青果巷",
            "persona": "gentle",
            "trip_id": trip,
            "direct_action": {"action": "add_suggestions", "params": {"names": ["青果巷"]}},
        },
    )
    assert proposed.status_code == 200, proposed.text
    body = proposed.json()
    assert body.get("action") == "plan.propose", body
    assert body.get("branch") == "unified_shortcut", body
    assert "青果巷" in (body.get("proposal") or {}).get("summary", "")
    assert "红梅公园" not in (body.get("proposal") or {}).get("summary", "")
    assert not model.calls
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1

    confirmed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "确认", "persona": "gentle", "trip_id": trip},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json().get("action") == "plan.accept", confirmed.text
    assert not model.calls
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 2
    names = {item.get("name") for item in current["plan"]["activities"]}
    assert "青果巷" in names
    assert "红梅公园" not in names


def test_replace_suggestions_structured_action_replaces_target(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    _seed_route(qa, owner, uuid.UUID(trip), legs={("Q", "D"): 600, ("D", "W"): 900, ("W", "R"): 1200})
    runtime = qa.app.state.runtime
    from app.services.pending_cards import read_pending
    from app.services.trip_chat import _save_suggestions

    target = {"activity_id": "M", "name": "博物馆", "day": 1, "start": "16:00", "end": "17:00"}
    _save_suggestions(
        runtime,
        owner,
        uuid.UUID(trip),
        [
            {"name": "青果巷", "place": "青果巷", "ref": "Q", "day": 1, "start": "16:00", "end": "17:20"},
            {"name": "红梅公园", "place": "红梅公园", "ref": "H", "day": 1, "start": "17:20", "end": "18:40"},
        ],
        replace_target=target,
    )
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel([final_message("好的，收到。")])
    runtime.agent_model = model

    proposed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={
            "text": "把博物馆换成青果巷",
            "persona": "gentle",
            "trip_id": trip,
            "direct_action": {"action": "replace_suggestions", "params": {"names": ["青果巷"]}},
        },
    )
    assert proposed.status_code == 200, proposed.text
    body = proposed.json()
    assert body.get("action") == "plan.propose", body
    assert body.get("branch") == "unified_shortcut", body
    summary = (body.get("proposal") or {}).get("summary", "")
    assert "博物馆" in summary and "青果巷" in summary, summary
    assert not model.calls
    assert qa.client.get(f"/api/v1/trips/{trip}/plan").json()["revision"] == 1

    confirmed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "确认", "persona": "gentle", "trip_id": trip},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json().get("action") == "plan.accept", confirmed.text
    assert not model.calls
    current = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
    assert current["revision"] == 2
    activities = current["plan"]["activities"]
    names = {item.get("name") for item in activities}
    assert "青果巷" in names
    assert "博物馆" not in names
    new_spot = next(item for item in activities if item.get("name") == "青果巷")
    assert new_spot["start"] == "16:00"
    pending = read_pending(runtime, owner, uuid.UUID(trip))
    assert not pending.get("replace_target")
    assert not pending.get("suggested")


def test_replace_phrase_creates_replace_proposal_without_model(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    _seed_route(qa, owner, uuid.UUID(trip))
    runtime = qa.app.state.runtime
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel([final_message("好的，收到。")])
    runtime.agent_model = model

    proposed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "把第1天的博物馆换一个地方", "persona": "gentle", "trip_id": trip},
    )
    assert proposed.status_code == 200, proposed.text
    body = proposed.json()
    assert body.get("action") in {"replace.recommend", "chat"}, body
    assert body.get("branch") == "unified_shortcut", body
    assert not model.calls
    assert "博物馆" in body.get("text", "")


def test_replace_pending_target_converts_add_request_into_replacement(qa, monkeypatch):
    csrf, owner, trip = _open_trip(qa)
    _seed_route(qa, owner, uuid.UUID(trip), legs={("Q", "D"): 600, ("D", "W"): 900, ("W", "R"): 1200})
    runtime = qa.app.state.runtime
    from app.services.trip_chat import _save_suggestions

    _save_suggestions(
        runtime,
        owner,
        uuid.UUID(trip),
        [{"name": "青果巷", "place": "青果巷", "ref": "Q", "day": 1, "start": "16:00", "end": "17:20"}],
        replace_target={"activity_id": "M", "name": "博物馆", "day": 1, "start": "16:00", "end": "17:00"},
    )
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel([final_message("好的，收到。")])
    runtime.agent_model = model

    proposed = qa.client.post(
        "/api/v1/turns",
        headers=_h(csrf),
        json={"text": "加上青果巷", "persona": "gentle", "trip_id": trip},
    )
    assert proposed.status_code == 200, proposed.text
    body = proposed.json()
    assert body.get("action") == "plan.propose", body
    summary = (body.get("proposal") or {}).get("summary", "")
    assert "替换" in summary and "博物馆" in summary and "青果巷" in summary, summary
    assert not model.calls
