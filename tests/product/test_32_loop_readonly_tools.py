"""R7 只读工具循环。模拟决策不代表真实模型成绩。"""
import os
import uuid

import pytest

from app.agents.loop.core import Scope, Session, run_turn
from app.agents.loop.entry import open_session, run_loop_turn
from app.agents.loop.gateway import Gateway
from app.agents.loop.port import ProjectPort
from app.agents.loop.simulate import ObservingModel, SimulatedSend
from app.agents.loop.transport import ToolTransport, live_budget, loop_enabled
from app.core.net import external_requests
from tools.m11_r7_qa import QaApp, write_counts

TURNS = (
    "河岸散步想挪晚一些。",
    "那就 19:26。",
    "改到 19:15 吧。另外把窗台薄荷收进手账，重新做一本。",
)


@pytest.fixture
def qa():
    app = QaApp()
    try:
        yield app
    finally:
        app.close()


def _open(qa: QaApp, *, travel: int = 20, swap: bool = False):
    username, password, owner_id = qa.provision()
    csrf = qa.login(username, password)
    seed = qa.seed(csrf, owner_id, travel=travel, swap=swap)
    trip_id = uuid.UUID(seed["trip_id"])
    thread = "th-" + uuid.uuid4().hex[:8]
    port = ProjectPort(qa.app.state.runtime, owner_id, trip_id, thread)
    scope = Scope(str(owner_id), str(trip_id), thread)
    return owner_id, trip_id, seed, port, scope


def _session(port, scope):
    send = SimulatedSend()
    model = Gateway(send, enabled=True, limit=18)
    session = Session(scope)
    rows = []
    for text in TURNS:
        rows.append(run_turn(session, scope, text, model, port, max_steps=6))
    return session, rows, model


def test_draft_visits_follow_travel_day():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.services.trip_drafts import parse_spoken_draft

    class Runtime:
        clock = staticmethod(lambda: datetime(2026, 10, 4, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai")))

    draft = parse_spoken_draft(Runtime(), "今天和明天两个人逛上海，总共花一千二。今天傍晚六点到外滩看夜景，明天想去旧书店。先给我看看安排。")
    assert [item["place"] for item in draft["activities"]] == ["外滩", "旧书店"]


def test_confirm_and_redo_are_control_speech():
    from app.journal.capture import is_control_speech

    assert is_control_speech("确认。")
    assert is_control_speech("重做。")
    assert not is_control_speech("窗边坐了一会儿，确认今晚不下雨。")


def test_ticket_correction_does_not_splice():
    from app.journal.moments import rewrite_corrected_quote

    after = rewrite_corrected_quote(
        "我把它轻轻夹回原来的那一页。",
        "刚才那句写错了。其实是夹进车票夹，帮我把旅行记录里的原来的那一页改掉。",
    )
    assert after == "我把它夹进车票夹。"
    assert "夹回夹进" not in after


def test_default_loop_stays_off(monkeypatch):
    monkeypatch.delenv("TM_AGENT_LOOP", raising=False)
    monkeypatch.delenv("TM_AGENT_LOOP_LIVE", raising=False)
    monkeypatch.delenv("TM_AGENT_LOOP_BUDGET", raising=False)
    assert loop_enabled() is False
    assert live_budget() == 0
    with pytest.raises(RuntimeError, match="LOOP_DISABLED"):
        open_session(None, uuid.uuid4(), uuid.uuid4(), "t")
    transport = ToolTransport("https://example.invalid", "unused", "qwen-plus")
    with pytest.raises(RuntimeError, match="PROVIDER_DISABLED_OR_BUDGET"):
        transport(messages=[], tools=[])


def test_three_turns_preview_without_writes(qa, monkeypatch):
    monkeypatch.setenv("TM_AGENT_LOOP", "1")
    owner_id, trip_id, seed, port, scope = _open(qa)
    before = write_counts(qa.app.state.runtime, owner_id, trip_id)
    external_before = external_requests
    send = SimulatedSend()
    model = Gateway(send, enabled=True, limit=18)
    session = Session(scope)
    rows = [run_turn(session, scope, TURNS[0], model, port, max_steps=6)]
    assert session.focus.get("slot") == "time"
    rows.append(run_turn(session, scope, TURNS[1], model, port, max_steps=6))
    assert session.focus.get("slot") == "time"
    rows.append(run_turn(session, scope, TURNS[2], model, port, max_steps=6))
    after = write_counts(qa.app.state.runtime, owner_id, trip_id)
    assert before == after
    assert external_requests == external_before
    assert rows[0]["status"] == "ask"
    assert rows[0]["cards"] == []
    assert "19:25" not in "".join(rows[0]["messages"])
    assert rows[1]["status"] == "ask"
    assert rows[1]["cards"] == []
    assert any("19:25" in item for item in rows[1]["messages"])
    assert not any("19:15–19:45" in item for item in rows[1]["messages"])
    assert rows[2]["status"] == "preview"
    domains = [card["domain"] for card in rows[2]["cards"]]
    assert domains == ["plan", "journal"]
    plan = rows[2]["cards"][0]
    book = rows[2]["cards"][1]
    assert plan["start"] == "19:15" and plan["end"] == "19:45"
    assert plan["needs_confirm"] is True and book["needs_confirm"] is True
    assert "窗台薄荷" in book["summary"]
    assert [op["op"] for op in book["ops"]] == ["journal.include", "journal.build"]
    blob = str(rows)
    assert seed["walk_id"] not in blob
    assert seed["quest_id"] not in blob
    assert "窗边有一盆还没授权的植物" not in blob
    assert model.calls <= 18
    tools = [step.get("tool") for row in rows for step in row["trace"]]
    assert "itinerary" in tools and "sources" in tools and "preview_move" in tools and "preview_book" in tools


def test_travel_thirty_moves_latest_start(qa):
    owner_id, trip_id, seed, port, scope = _open(qa, travel=30)
    before = write_counts(qa.app.state.runtime, owner_id, trip_id)
    _session_obj, rows, _model = _session(port, scope)
    assert write_counts(qa.app.state.runtime, owner_id, trip_id) == before
    assert any("19:15" in item for item in rows[1]["messages"])
    assert not any("19:25" in item for item in rows[1]["messages"])
    assert rows[2]["cards"][0]["start"] == "19:15"


def test_swapped_ids_still_bind_from_readback(qa):
    _owner, _trip, seed, port, scope = _open(qa, swap=True)
    _session_obj, rows, _model = _session(port, scope)
    view = port.itinerary(scope)
    walk = next(item for item in view["activities"] if item["name"] == "河岸散步")
    assert walk["id"].startswith("a")
    assert seed["walk_id"] != walk["id"]
    assert rows[2]["cards"][0]["target"] == walk["id"]
    assert rows[0]["status"] == "ask"


def test_negation_and_consult_do_not_preview(qa):
    _owner, _trip, _seed, port, scope = _open(qa)
    view = port.itinerary(scope)
    walk = next(item for item in view["activities"] if item["name"] == "河岸散步")
    held = port.move(scope, "河岸散步先别改，只是问问。", {}, view["revision"], walk["id"], "19:15")
    spoken = port.move(scope, "她说要改到 19:15。", {"target": walk["id"]}, view["revision"], walk["id"], "19:15")
    vague = port.move(scope, "刚才那条改到 19:15。", {"target": walk["id"]}, view["revision"], walk["id"], "19:15")
    sources = port.sources(scope)
    mint = next(item for item in sources["sources"] if item["label"] == "窗台薄荷")
    only = port.book(scope, "只用目前能用的素材，重新做一本。", sources["revision"], [mint["id"]])
    assert held["code"] == "NOT_APPROVED"
    assert spoken["code"] == "NOT_APPROVED"
    assert vague["code"] == "AMBIGUOUS"
    assert only["code"] == "NOT_APPROVED"


def test_other_account_cannot_read(qa):
    _owner, trip_id, _seed, _port, _scope = _open(qa)
    _user2, _pw, other = qa.provision("r7b")
    stranger = ProjectPort(qa.app.state.runtime, other, trip_id, "th-x")
    scope = Scope(str(other), str(trip_id), "th-x")
    with pytest.raises(PermissionError):
        stranger.itinerary(scope)


def test_entry_requires_switch(qa, monkeypatch):
    monkeypatch.setenv("TM_AGENT_LOOP", "1")
    username, password, owner_id = qa.provision()
    csrf = qa.login(username, password)
    seed = qa.seed(csrf, owner_id)
    trip_id = uuid.UUID(seed["trip_id"])
    session, port, scope = open_session(qa.app.state.runtime, owner_id, trip_id, "th-entry")
    model = Gateway(SimulatedSend(ObservingModel()), enabled=True, limit=6)
    result = run_loop_turn(session, port, scope, TURNS[0], model)
    assert result["status"] == "ask"
    assert result["cards"] == []
    assert os.environ.get("TM_AGENT_LOOP") == "1"
