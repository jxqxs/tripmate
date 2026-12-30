"""R10.1：真实失败复现、单次只读补读与焦点安全用例。"""
from __future__ import annotations

import json
import uuid
from copy import deepcopy
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from app.agents.loop.core import Scope, Session, run_turn
from app.agents.loop.port import ProjectPort
from app.agents.loop.store import load_loop
from app.services.trips import bind_user
from tools.m11_r7_qa import CLOCK, MINT_NATURAL, QaApp, headers, write_counts

ZONE = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 10, 4, 19, 0, tzinfo=ZONE)
T1 = "河岸散步想挪晚一些。"
T2 = "那就 19:26。"
T3 = "改到 19:15 吧。另外把窗台薄荷收进手账，重新做一本。"

RECORDED = [
    {"turn": 1, "step": 1, "tool": "itinerary", "arguments": {}, "observed_outcome": "READ"},
    {"turn": 1, "step": 2, "tool": "clarify", "arguments": {"slot": "time", "target": "a1"}, "observed_outcome": "ASK"},
    {"turn": 2, "step": 1, "tool": "preview_move", "arguments": {"target": "a1", "start": "19:26"}, "observed_outcome": "READ_FIRST"},
]


class ReplayModel:
    """按录制的工具名与参数逐次返回，不解析自然语言。"""

    def __init__(self, calls: list[tuple[str, dict]]):
        self.calls = list(calls)
        self.seen_messages: list[list[dict]] = []
        self.index = 0

    def __call__(self, *, messages, tools):
        self.seen_messages.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        if self.index >= len(self.calls):
            raise AssertionError("model called more times than recorded")
        name, args = self.calls[self.index]
        self.index += 1
        return {
            "tool_calls": [
                {
                    "id": f"call_r101_{self.index}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                }
            ]
        }


def _settle(*, cards, notes, focus, plan, sources, trace):
    return "return" if cards or notes else "wait"


def _call(name: str, args: dict, uid: str = "call_1") -> dict:
    return {
        "tool_calls": [
            {
                "id": uid,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }
        ]
    }


def _focus_turn(qa: QaApp, *, travel: int = 20):
    username, password, owner_id, trip_id, seed, port, scope = _open(qa, travel=travel)
    view = port.itinerary(scope)
    walk = next(item for item in view["activities"] if item["name"] == "河岸散步")
    session = Session(scope)
    first_model = ReplayModel([("itinerary", {}), ("clarify", {"slot": "time", "target": walk["id"]})])
    first = run_turn(session, scope, T1, first_model, port, max_steps=6, settle=_settle, now=NOW)
    assert first["status"] == "ask"
    return owner_id, trip_id, seed, port, scope, session, walk


def _mutate_payload(qa: QaApp, owner_id: uuid.UUID, trip_id: uuid.UUID, mutate, *, revision: int | None = None):
    runtime = qa.app.state.runtime
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text("SELECT revision, payload FROM app.plan_versions WHERE trip_id = :trip ORDER BY revision DESC LIMIT 1"),
            {"trip": trip_id},
        ).mappings().first()
        payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
        mutate(payload)
        if revision is None:
            conn.execute(
                text("UPDATE app.plan_versions SET payload = CAST(:payload AS jsonb) WHERE trip_id = :trip AND revision = :rev"),
                {"payload": json.dumps(payload, ensure_ascii=False), "trip": trip_id, "rev": int(row["revision"])},
            )
        else:
            conn.execute(
                text("UPDATE app.plan_versions SET payload = CAST(:payload AS jsonb), revision = :new WHERE trip_id = :trip AND revision = :rev"),
                {"payload": json.dumps(payload, ensure_ascii=False), "trip": trip_id, "rev": int(row["revision"]), "new": revision},
            )


def _session_copy(session: Session) -> Session:
    return Session(session.scope, deepcopy(session.focus))


def _open(qa: QaApp, *, travel: int = 20, swap: bool = False):
    username, password, owner_id = qa.provision("r101")
    csrf = qa.login(username, password)
    seed = qa.seed(csrf, owner_id, travel=travel, swap=swap, mint_text=MINT_NATURAL)
    trip_id = uuid.UUID(seed["trip_id"])
    thread = "th-" + uuid.uuid4().hex[:8]
    port = ProjectPort(qa.app.state.runtime, owner_id, trip_id, thread)
    scope = Scope(str(owner_id), str(trip_id), thread)
    return username, password, owner_id, trip_id, seed, port, scope


@pytest.fixture
def qa():
    app = QaApp()
    try:
        yield app
    finally:
        app.close()


def _count(port: ProjectPort):
    counts = {"itinerary": 0, "move": 0}
    original_itinerary = port.itinerary
    original_move = port.move

    def itinerary(scope):
        counts["itinerary"] += 1
        return original_itinerary(scope)

    def move(scope, text, focus, revision, target, start):
        counts["move"] += 1
        return original_move(scope, text, focus, revision, target, start)

    port.itinerary = itinerary
    port.move = move
    return counts


def test_recorded_r10_actions_recover_after_direct_preview_move(qa):
    _username, _password, owner_id, trip_id, seed, port, scope = _open(qa)
    before = write_counts(qa.app.state.runtime, owner_id, trip_id)
    view = port.itinerary(scope)
    walk = next(item for item in view["activities"] if item["name"] == "河岸散步")
    assert walk["id"] == RECORDED[1]["arguments"]["target"] == RECORDED[2]["arguments"]["target"] == "a1"
    session = Session(scope)

    first_model = ReplayModel([(row["tool"], row["arguments"]) for row in RECORDED if row["turn"] == 1])
    first = run_turn(session, scope, T1, first_model, port, max_steps=6, settle=_settle)
    assert first["status"] == "ask"
    assert first["cards"] == []
    assert session.focus.get("slot") == "time"
    assert session.focus.get("target") == "a1"

    counts = _count(port)
    second_model = ReplayModel([(row["tool"], row["arguments"]) for row in RECORDED if row["turn"] == 2])
    second = run_turn(session, scope, T2, second_model, port, max_steps=6, settle=_settle)

    assert second["status"] == "ask", second
    assert second["cards"] == []
    assert counts["move"] == 1
    # 只有一次内部只读补读，不新增供应商模型消息。
    assert counts["itinerary"] == 1
    assert len(second_model.seen_messages) == 1
    assert "20:16" in second["messages"][0] and "14 分钟" in second["messages"][0]
    assert "还差 1 分钟" in second["messages"][0] and "最晚 19:25" in second["messages"][0]
    trace = second["trace"]
    assert any(step.get("tool") == "preview_move" and step.get("outcome") == "CONFLICT" for step in trace)
    prerequisite = [step for step in trace if step.get("origin") == "server_prerequisite"]
    assert len(prerequisite) == 1
    assert prerequisite[0]["tool"] == "itinerary"
    assert prerequisite[0]["parent_call_id"] == trace[0]["call_id"]
    assert prerequisite[0]["revision"] == 1
    assert session.focus.get("slot") == "time" and session.focus.get("target") == "a1"
    assert write_counts(qa.app.state.runtime, owner_id, trip_id) == before


def test_focus_payload_does_not_leak_internal_identifiers(qa):
    _username, _password, _owner_id, _trip_id, seed, port, scope = _open(qa)
    view = port.itinerary(scope)
    walk = next(item for item in view["activities"] if item["name"] == "河岸散步")
    session = Session(scope)
    first_model = ReplayModel([("itinerary", {}), ("clarify", {"slot": "time", "target": walk["id"]})])
    run_turn(session, scope, T1, first_model, port, max_steps=6, settle=_settle)
    second_model = ReplayModel([("preview_move", {"target": walk["id"], "start": "19:26"})])
    run_turn(session, scope, T2, second_model, port, max_steps=6, settle=_settle)
    payload = json.dumps(second_model.seen_messages, ensure_ascii=False)
    assert seed["walk_id"] not in payload
    assert str(scope.user) not in payload and str(scope.trip) not in payload
    user = json.loads(next(m for m in second_model.seen_messages[0] if m["role"] == "user")["content"])
    assert user["focus"] == {"slot": "time", "target": walk["id"]}


def test_existing_itinerary_path_has_zero_internal_reads(qa):
    _owner, _trip, _seed, port, scope, session, walk = _focus_turn(qa)
    counts = _count(port)
    conflict_model = ReplayModel([("itinerary", {}), ("preview_move", {"target": walk["id"], "start": "19:26"})])
    conflict = run_turn(session, scope, T2, conflict_model, port, max_steps=6, settle=_settle, now=NOW)
    assert conflict["status"] == "ask" and conflict["cards"] == []
    assert counts == {"itinerary": 1, "move": 1}
    trace = conflict["trace"]
    assert not any(step.get("origin") == "server_prerequisite" for step in trace)
    assert any(step.get("tool") == "itinerary" and step.get("outcome") == "READ" for step in trace)

    fit_session = _session_copy(session)
    fit_model = ReplayModel([("itinerary", {}), ("preview_move", {"target": walk["id"], "start": "19:15"})])
    fit = run_turn(fit_session, scope, "改到 19:15 吧。", fit_model, port, max_steps=6, settle=_settle, now=NOW)
    assert fit["status"] == "preview" and [c["domain"] for c in fit["cards"]] == ["plan"]
    assert not any(step.get("origin") == "server_prerequisite" for step in fit["trace"])


def test_scope_thread_and_expired_focus_never_recover(qa):
    _owner, _trip, seed, port, scope, session, walk = _focus_turn(qa)
    counts = _count(port)
    other = Scope("other-user", str(uuid.uuid4()), "other-thread")
    cases = []
    for field, value in (("user", "other-user"), ("trip", str(uuid.uuid4())), ("thread", "other-thread")):
        new_scope = Scope(**{**scope.__dict__, field: value})
        sess = Session(new_scope, deepcopy(session.focus))
        cases.append((field, new_scope, sess, NOW, "SCOPE_MISMATCH"))
    expired = deepcopy(session.focus)
    expired["expires"] = NOW.isoformat()
    cases.append(("expired", scope, Session(scope, expired), NOW, "EXPIRED"))
    for label, run_scope, sess, now, expected in cases:
        model = ReplayModel([("preview_move", {"target": walk["id"], "start": "19:26"})])
        result = run_turn(sess, run_scope, T2, model, port, max_steps=6, settle=_settle, now=now)
        assert result["status"] == "stopped" and result["reason"] == expected, (label, result)
        assert result["cards"] == [] and result["trace"][0]["outcome"] == expected
        assert counts == {"itinerary": 0, "move": 0}, label
        assert seed["walk_id"] not in json.dumps([result, model.seen_messages], ensure_ascii=False)
        assert all(step.get("origin") != "server_prerequisite" for step in result["trace"])
    assert other.user != scope.user


def test_time_evidence_rejects_vague_hallucinated_negative_and_consult(qa):
    owner, trip, _seed, port, scope, session, walk = _focus_turn(qa)
    before = write_counts(qa.app.state.runtime, owner, trip)
    counts = _count(port)
    cases = [
        ("那就改吧。", "19:26", "ASK_TIME"),
        ("那就 19:26。", "19:15", "ASK_TIME"),
        ("那就 19:26 和 19:15。", "19:26", "ASK_OR_NOOP"),
        ("不用改了。", "19:26", "ASK_OR_NOOP"),
        ("她说要改到 19:26。", "19:26", "ASK_OR_NOOP"),
        ("比如 19:26 吧。", "19:26", "ASK_OR_NOOP"),
        ("19:26 怎么样？", "19:26", "ASK_OR_NOOP"),
        ("怎么改到 19:26？", "19:26", "ASK_OR_NOOP"),
    ]
    for text, start, expected in cases:
        sess = _session_copy(session)
        model = ReplayModel([("preview_move", {"target": walk["id"], "start": start})])
        result = run_turn(sess, scope, text, model, port, max_steps=6, settle=_settle, now=NOW)
        assert result["status"] == "stopped" and result["reason"] == expected, (text, result)
        assert result["cards"] == [] and counts == {"itinerary": 0, "move": 0}
        assert all(step.get("origin") != "server_prerequisite" for step in result["trace"])
    assert write_counts(qa.app.state.runtime, owner, trip) == before


def test_target_mismatch_and_forged_arguments_stop_before_read(qa):
    _owner, _trip, _seed, port, scope, session, walk = _focus_turn(qa)
    counts = _count(port)
    other_target = ReplayModel([("preview_move", {"target": "a99", "start": "19:26"})])
    mismatch = run_turn(_session_copy(session), scope, T2, other_target, port, max_steps=6, settle=_settle, now=NOW)
    assert mismatch["status"] == "stopped" and mismatch["reason"] == "TARGET_CHANGED"
    assert counts == {"itinerary": 0, "move": 0}

    class Forged:
        def __call__(self, *, messages, tools):
            return _call("preview_move", {"target": walk["id"], "start": "19:26", "allowed": True})

    forged = run_turn(_session_copy(session), scope, T2, Forged(), port, max_steps=6, settle=_settle, now=NOW)
    assert forged["status"] == "stopped" and forged["reason"] == "BAD_ARGUMENTS"
    assert counts == {"itinerary": 0, "move": 0}
    prereq = [step for step in forged["trace"] if step.get("origin") == "server_prerequisite"]
    assert prereq == []


def test_reordered_plan_still_previews_the_same_stable_target(qa):
    owner, trip, _seed, port, scope, session, walk = _focus_turn(qa)
    _mutate_payload(qa, owner, trip, lambda payload: payload["activities"].reverse())
    counts = _count(port)
    model = ReplayModel([("preview_move", {"target": walk["id"], "start": "19:26"})])
    result = run_turn(session, scope, T2, model, port, max_steps=6, settle=_settle, now=NOW)
    assert result["status"] == "ask" and result["cards"] == []
    assert "20:16 到站" in result["messages"][0] and "最晚 19:25" in result["messages"][0]
    assert counts == {"itinerary": 1, "move": 1}
    prereq = [step for step in result["trace"] if step.get("origin") == "server_prerequisite"]
    assert len(prereq) == 1 and prereq[0]["parent_call_id"] == result["trace"][0]["call_id"]
    assert session.focus["target"] == walk["id"] and session.focus["stable"] == str(_seed["walk_id"])


def test_changed_ids_duplicate_name_deleted_or_locked_target(qa):
    mutations = [
        ("changed_ids", lambda payload: [a.__setitem__("id", "new" + a["id"]) for a in payload["activities"]], "ASK_TARGET"),
        (
            "duplicate_name",
            lambda payload: payload["activities"].append({**deepcopy(payload["activities"][0]), "id": "dup-" + uuid.uuid4().hex[:8]}),
            "AMBIGUOUS",
        ),
        ("deleted", lambda payload: payload.__setitem__("activities", [a for a in payload["activities"] if a["name"] != "河岸散步"]), "ASK_TARGET"),
        (
            "locked",
            lambda payload: [a.__setitem__("locked", True) for a in payload["activities"] if a["name"] == "河岸散步"],
            "LOCKED",
        ),
    ]
    for label, mutate, expected in mutations:
        owner, trip, _seed, port, scope, session, walk = _focus_turn(qa)
        _mutate_payload(qa, owner, trip, mutate)
        counts = _count(port)
        model = ReplayModel([("preview_move", {"target": walk["id"], "start": "19:26"})])
        result = run_turn(session, scope, T2, model, port, max_steps=6, settle=_settle, now=NOW)
        assert result["status"] == "stopped" and result["reason"] == expected, (label, result)
        assert result["cards"] == [] and counts == {"itinerary": 1, "move": 0}, label
        prereq = [step for step in result["trace"] if step.get("origin") == "server_prerequisite"]
        assert len(prereq) == 1 and prereq[0]["validation"] == expected, label


def test_version_change_and_read_failure_have_no_retry_or_old_snapshot(qa):
    owner, trip, _seed, port, scope, session, walk = _focus_turn(qa)
    _mutate_payload(qa, owner, trip, lambda payload: None, revision=2)
    counts = _count(port)
    stale_model = ReplayModel([("preview_move", {"target": walk["id"], "start": "19:26"})])
    stale = run_turn(_session_copy(session), scope, T2, stale_model, port, max_steps=6, settle=_settle, now=NOW)
    assert stale["status"] == "stopped" and stale["reason"] == "STALE"
    assert stale["cards"] == [] and counts == {"itinerary": 1, "move": 0}
    prereq = [step for step in stale["trace"] if step.get("origin") == "server_prerequisite"]
    assert prereq[0]["revision"] == 2 and prereq[0]["validation"] == "STALE"

    owner2, trip2, _seed2, port2, scope2, session2, walk2 = _focus_turn(qa)
    calls = {"itinerary": 0, "move": 0}
    original = port2.itinerary
    original_move = port2.move

    def broken_itinerary(scope_arg):
        calls["itinerary"] += 1
        raise TimeoutError("disconnected")

    def spy_move(*args, **kwargs):
        calls["move"] += 1
        return original_move(*args, **kwargs)

    port2.itinerary = broken_itinerary
    port2.move = spy_move
    model = ReplayModel([("preview_move", {"target": walk2["id"], "start": "19:26"})])
    failed = run_turn(session2, scope2, T2, model, port2, max_steps=6, settle=_settle, now=NOW)
    assert failed["status"] == "stopped" and failed["reason"] == "READ_FAILED"
    assert failed["cards"] == [] and calls == {"itinerary": 1, "move": 0}
    assert "暂时读不到当前行程" in failed["messages"][0]
    assert session2.focus == {}
    prereq = [step for step in failed["trace"] if step.get("origin") == "server_prerequisite"]
    assert prereq[0]["outcome"] == "READ_FAILED"
    port2.itinerary = original


def test_repeated_preview_action_has_one_read_and_one_move(qa):
    _owner, _trip, _seed, port, scope, session, walk = _focus_turn(qa)
    counts = _count(port)
    model = ReplayModel(
        [
            ("preview_move", {"target": walk["id"], "start": "19:26"}),
            ("preview_move", {"target": walk["id"], "start": "19:26"}),
        ]
    )
    result = run_turn(session, scope, T2, model, port, max_steps=6, settle=lambda **kw: "wait", now=NOW)
    assert result["status"] == "stopped" and result["reason"] == "REPEATED_ACTION"
    assert counts == {"itinerary": 1, "move": 1}
    assert len(model.seen_messages) == 2
    model_steps = [step for step in result["trace"] if step.get("tool") and step.get("origin") != "server_prerequisite"]
    assert [step.get("tool") for step in model_steps] == ["preview_move", "preview_move"]
    assert model_steps[-1]["outcome"] == "REPEATED_ACTION"


def test_transfer_thirty_recovery_uses_actual_window_then_previews_19_15(qa):
    _owner, _trip, _seed, port, scope, session, walk = _focus_turn(qa, travel=30)
    counts = _count(port)
    conflict_model = ReplayModel([("preview_move", {"target": walk["id"], "start": "19:26"})])
    conflict = run_turn(session, scope, T2, conflict_model, port, max_steps=6, settle=_settle, now=NOW)
    assert conflict["status"] == "ask" and conflict["cards"] == []
    assert "20:26 到站" in conflict["messages"][0]
    assert "最晚 19:15" in conflict["messages"][0] and "19:25" not in conflict["messages"][0]
    assert counts == {"itinerary": 1, "move": 1}

    fit_model = ReplayModel([("preview_move", {"target": walk["id"], "start": "19:15"})])
    fit = run_turn(session, scope, "那就 19:15。", fit_model, port, max_steps=6, settle=_settle, now=NOW)
    assert fit["status"] == "preview"
    card = fit["cards"][0]
    assert card["domain"] == "plan" and card["start"] == "19:15" and card["end"] == "19:45"
    assert counts == {"itinerary": 2, "move": 2}


def test_preview_move_with_hold_journal_never_creates_journal_card(qa):
    owner, trip, _seed, port, scope, session, walk = _focus_turn(qa)
    before = write_counts(qa.app.state.runtime, owner, trip)
    counts = _count(port)
    original_book = port.book
    book_calls = {"n": 0}

    def spy_book(*args, **kwargs):
        book_calls["n"] += 1
        return original_book(*args, **kwargs)

    port.book = spy_book
    text = "改到 19:15 吧，只改行程，手账别动。"
    model = ReplayModel(
        [
            ("preview_move", {"target": walk["id"], "start": "19:15"}),
            ("sources", {}),
            ("preview_book", {"include": []}),
        ]
    )

    def settle(*, cards, notes, focus, plan, sources, trace):
        return "return" if notes.get("journal") else "wait"

    result = run_turn(session, scope, text, model, port, max_steps=6, settle=settle, now=NOW)
    assert result["status"] == "preview"
    assert [card["domain"] for card in result["cards"]] == ["plan"]
    assert counts == {"itinerary": 1, "move": 1}
    assert book_calls["n"] == 1
    assert any(step.get("tool") == "preview_book" and step.get("outcome") == "NOT_APPROVED" for step in result["trace"])
    assert write_counts(qa.app.state.runtime, owner, trip) == before
    port.book = original_book


def test_revoking_source_after_journal_card_blocks_accept_and_old_card_replay(monkeypatch):
    monkeypatch.setenv("TM_COMPANION_LOOP", "1")
    monkeypatch.setenv("TM_COMPANION_LOOP_SIM", "1")
    app = QaApp()
    try:
        username, password, owner = app.provision("r101j")
        csrf = app.login(username, password)
        seed = app.seed(csrf, owner, mint_text=MINT_NATURAL)
        trip = seed["trip_id"]
        before = write_counts(app.app.state.runtime, owner, uuid.UUID(trip))
        first = app.client.post("/api/v1/turns", headers=headers(csrf), json={"text": T1, "persona": "gentle", "trip_id": trip})
        assert first.status_code == 200 and first.json()["branch"] == "loop", first.text
        thread_id = first.json()["thread_id"]
        second = app.client.post(
            "/api/v1/turns",
            headers=headers(csrf),
            json={"text": T2, "persona": "gentle", "trip_id": trip, "thread_id": thread_id},
        )
        assert second.status_code == 200 and "19:25" in second.json()["text"], second.text
        third = app.client.post(
            "/api/v1/turns",
            headers=headers(csrf),
            json={"text": T3, "persona": "gentle", "trip_id": trip, "thread_id": thread_id},
        )
        assert third.status_code == 200, third.text
        card = third.json()["journal_card"]
        assert card and third.json().get("proposal")
        revoked = app.client.post(
            f"/api/v1/quests/{seed['quest_id']}/actions",
            headers=headers(csrf),
            json={"action": "forget"},
        )
        assert revoked.status_code == 200, revoked.text
        blocked = app.client.post(
            f"/api/v1/trips/{trip}/loop-journal/{card['card_id']}/decisions",
            headers=headers(csrf, uuid.uuid4().hex),
            json={"decision": "accept"},
        )
        assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "SOURCE_CHANGED"
        after = write_counts(app.app.state.runtime, owner, uuid.UUID(trip))
        assert after["books"] == before["books"] and after["grants"] == before["grants"]
        old_retry = app.client.post(
            f"/api/v1/trips/{trip}/loop-journal/{card['card_id']}/decisions",
            headers=headers(csrf, uuid.uuid4().hex),
            json={"decision": "accept"},
        )
        assert old_retry.status_code == 404
        pending = app.client.get(f"/api/v1/trips/{trip}/pending-cards", headers=headers(csrf)).json()
        assert "journal_card" not in pending
    finally:
        app.close()
        monkeypatch.delenv("TM_COMPANION_LOOP", raising=False)
        monkeypatch.delenv("TM_COMPANION_LOOP_SIM", raising=False)


class _DirectScriptModel:
    """Dialogue stand-in that deliberately skips itinerary after a saved time question."""

    def __init__(self):
        self.calls = 0

    def __call__(self, *, messages, tools):
        self.calls += 1
        user = json.loads(messages[1]["content"])
        text = user["text"]
        focus = user.get("focus") or {}
        receipts = [json.loads(item["content"]) for item in messages if item.get("role") == "tool"]
        last = receipts[-1] if receipts else {}
        if text == T1:
            if not any("activities" in item for item in receipts):
                return _call("itinerary", {}, f"m{self.calls}")
            walk = next(item for item in last["activities"] if item["name"] == "河岸散步")
            return _call("clarify", {"slot": "time", "target": walk["id"]}, f"m{self.calls}")
        clock = "19:15" if text.startswith("改到 19:15") else "19:26"
        if not receipts:
            target = str(focus.get("target") or "a1")
            return _call("preview_move", {"target": target, "start": clock}, f"m{self.calls}")
        if text.startswith("改到 19:15"):
            if "sources" not in last:
                return _call("sources", {}, f"m{self.calls}")
            mint = next(item for item in last["sources"] if item["label"] == "窗台薄荷")
            return _call("preview_book", {"include": [mint["id"]]}, f"m{self.calls}")
        return _call("finish", {}, f"m{self.calls}")


def test_bridge_persists_focus_recovers_t2_keeps_dual_card_and_isolates_new_thread(qa, monkeypatch):
    import app.agents.loop.bridge as bridge

    monkeypatch.setenv("TM_COMPANION_LOOP", "1")
    script = _DirectScriptModel()
    monkeypatch.setattr(bridge, "_model", lambda *args, **kwargs: (script, "simulated"))
    username, password, owner = qa.provision("r101b")
    csrf = qa.login(username, password)
    seed = qa.seed(csrf, owner, mint_text=MINT_NATURAL)
    trip = seed["trip_id"]
    runtime = qa.app.state.runtime
    before = write_counts(runtime, owner, uuid.UUID(trip))

    first = qa.client.post("/api/v1/turns", headers=headers(csrf), json={"text": T1, "persona": "gentle", "trip_id": trip})
    assert first.status_code == 200 and first.json()["branch"] == "loop", first.text
    thread_id = first.json()["thread_id"]
    saved = load_loop(runtime, owner, uuid.UUID(trip), thread_id)
    assert saved["focus"]["slot"] == "time" and saved["focus"]["stable"] == seed["walk_id"]
    assert saved["focus"]["thread"] == thread_id and saved["focus"]["expires"]

    second = qa.client.post(
        "/api/v1/turns",
        headers=headers(csrf),
        json={"text": T2, "persona": "gentle", "trip_id": trip, "thread_id": thread_id},
    )
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["branch"] == "loop" and "19:25" in body["text"] and "proposal" not in body
    saved2 = load_loop(runtime, owner, uuid.UUID(trip), thread_id)
    prereq = [step for step in saved2["trace"] if step.get("origin") == "server_prerequisite"]
    assert len(prereq) == 1 and prereq[0]["tool"] == "itinerary" and prereq[0]["revision"] == 1
    model_steps = [step for step in saved2["trace"] if step.get("call_id")]
    assert prereq[0]["parent_call_id"] == model_steps[0]["call_id"]
    assert [step["tool"] for step in model_steps] == ["preview_move"]
    assert saved2["focus"]["slot"] == "time" and saved2["focus"]["stable"] == seed["walk_id"]

    # Starting a fresh thread with the same follow-up sentence must not reuse the old focus.
    isolated = qa.client.post("/api/v1/turns", headers=headers(csrf), json={"text": T2, "persona": "gentle", "trip_id": trip})
    assert isolated.status_code == 200, isolated.text
    fresh = isolated.json()
    assert fresh["thread_id"] != thread_id and fresh["branch"] == "loop"
    assert fresh.get("loop_status") == "stopped" and fresh.get("loop_reason") == "READ_FIRST"
    assert "19:25" not in fresh["text"] and "proposal" not in fresh
    old = load_loop(runtime, owner, uuid.UUID(trip), thread_id)
    assert old["focus"]["stable"] == seed["walk_id"]
    before_third = write_counts(runtime, owner, uuid.UUID(trip))
    assert before_third == before

    third = qa.client.post(
        "/api/v1/turns",
        headers=headers(csrf),
        json={"text": T3, "persona": "gentle", "trip_id": trip, "thread_id": thread_id},
    )
    assert third.status_code == 200, third.text
    third_body = third.json()
    assert third_body.get("proposal") and third_body.get("journal_card")
    assert "19:15" in third_body["proposal"]["summary"] and "窗台薄荷" in third_body["journal_card"]["summary"]
    after = write_counts(runtime, owner, uuid.UUID(trip))
    assert after["books"] == before["books"] and after["grants"] == before["grants"]
    assert after["plan_revision"] == before["plan_revision"]
    assert after["proposals"] == before["proposals"] + 1
