"""R10 second-level return window and live quota ledger tests (offline)."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.agents.loop.core import Scope
from app.agents.loop.limit import Denied, begin_turn, quota, reserve
from app.agents.loop.port import ProjectPort
from app.agents.loop.transport import ToolTransport
from app.rules.travel import evaluate_return_window
from tools.m11_r7_qa import QaApp

ZONE = ZoneInfo("Asia/Shanghai")
DAY1 = datetime(2026, 10, 4, tzinfo=ZONE)


def _window(clock: str, *, day: int = 1, activity: int = 30 * 60, transfer: int = 20 * 60, buffer: int = 15 * 60, return_clock: str = "20:30", return_day: int = 1):
    h, m, s = [int(x) for x in (clock.split(":") + ["0"])[:3]]
    rh, rm, rs = [int(x) for x in (return_clock.split(":") + ["0"])[:3]]
    start = DAY1 + timedelta(days=day - 1, hours=h, minutes=m, seconds=s)
    ret = DAY1 + timedelta(days=return_day - 1, hours=rh, minutes=rm, seconds=rs)
    return evaluate_return_window(start_at=start, activity_seconds=activity, transfer_seconds=transfer, return_at=ret, buffer_seconds=buffer)


def test_return_window_boundaries_exact_seconds():
    fit = _window("19:15")
    assert fit["status"] == "fits"
    assert fit["arrival_at"].strftime("%H:%M") == "20:05"
    assert fit["remaining_seconds"] == 25 * 60
    assert fit["slack_seconds"] == 10 * 60

    zero = _window("19:25")
    assert zero["status"] == "fits" and zero["slack_seconds"] == 0
    assert zero["arrival_at"].strftime("%H:%M") == "20:15"

    one_second = _window("19:25:01")
    assert one_second["status"] == "buffer_short"
    assert one_second["short_seconds"] == 1
    assert one_second["latest_start"].strftime("%H:%M") == "19:25"

    short = _window("19:26")
    assert short["status"] == "buffer_short"
    assert short["remaining_seconds"] == 14 * 60 and short["short_seconds"] == 60
    assert short["arrival_at"].strftime("%H:%M") == "20:16"
    assert short["latest_start"].strftime("%H:%M") == "19:25"

    late = _window("19:41")
    assert late["status"] == "late"
    assert late["late_seconds"] == 60
    assert late["remaining_seconds"] == -60


def test_cross_day_and_transfer_boundaries():
    cross = _window("23:25", return_day=2, return_clock="00:30")
    assert cross["status"] == "fits" and cross["slack_seconds"] == 0
    assert cross["latest_start"] == DAY1 + timedelta(hours=23, minutes=25)
    cross_short = _window("23:25:01", return_day=2, return_clock="00:30")
    assert cross_short["status"] == "buffer_short" and cross_short["short_seconds"] == 1
    transfer30 = _window("19:25", transfer=30 * 60)
    assert transfer30["status"] == "buffer_short"
    assert transfer30["latest_start"].strftime("%H:%M") == "19:15"
    assert transfer30["late_seconds"] == 0 and transfer30["short_seconds"] == 600


def test_missing_or_naive_is_unknown():
    start = datetime(2026, 10, 4, 19, 15)
    ret = datetime(2026, 10, 4, 20, 30)
    assert evaluate_return_window(start_at=start, activity_seconds=1800, transfer_seconds=1200, return_at=ret, buffer_seconds=900)["status"] == "unknown"
    aware = start.replace(tzinfo=ZONE)
    ret_aware = ret.replace(tzinfo=ZONE)
    assert evaluate_return_window(start_at=aware, activity_seconds=1800, transfer_seconds=None, return_at=ret_aware, buffer_seconds=900)["status"] == "unknown"


def test_port_conflict_messages_and_cross_day(qa=None):
    qa = QaApp()
    try:
        username, password, owner = qa.provision("r10w")
        csrf = qa.login(username, password)
        seed = qa.seed(csrf, owner)
        trip_id = uuid.UUID(seed["trip_id"])
        port = ProjectPort(qa.app.state.runtime, owner, trip_id, "th-w")
        scope = Scope(str(owner), str(trip_id), "th-w")
        view = port.itinerary(scope)
        walk = next(item for item in view["activities"] if item["name"] == "河岸散步")
        # R11 focus contract includes the stable activity id and the revision it was asked under.
        focus = {"slot": "time", "target": walk["id"], "stable": seed["walk_id"], "revision": view["revision"]}
        short = port.move(scope, "改到 19:26。", focus, view["revision"], walk["id"], "19:26")
        assert short["code"] == "CONFLICT" and "card" not in short
        assert "20:16 到站，只剩 14 分钟" in short["message"]
        assert "还差 1 分钟" in short["message"]
        assert "最晚 19:25 出发" in short["message"]
        assert "少 0 分钟" not in short["message"]
        tiny = port.move(scope, "改到 19:25:01。", focus, view["revision"], walk["id"], "19:25:01")
        assert tiny["code"] == "CONFLICT" and "card" not in tiny
        assert "20:15:01 到站，只剩 14 分 59 秒" in tiny["message"]
        assert "还差 1 秒" in tiny["message"] and "最晚 19:25 出发" in tiny["message"]
        assert "少 0 分钟" not in tiny["message"]
        late = port.move(scope, "改到 19:41。", focus, view["revision"], walk["id"], "19:41")
        assert late["code"] == "CONFLICT" and "card" not in late and "晚于返程时刻 1 分钟" in late["message"]
        fits = port.move(scope, "改到 19:15。", focus, view["revision"], walk["id"], "19:15")
        assert fits["code"] == "PREVIEW" and fits["card"]["start"] == "19:15" and fits["card"]["end"] == "19:45"
    finally:
        qa.close()


def test_ledger_preallocates_and_denies_before_transport(tmp_path, monkeypatch):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setenv("TM_AGENT_LOOP", "1")
    monkeypatch.setenv("TM_AGENT_LOOP_LIVE", "1")
    monkeypatch.setenv("TM_AGENT_LOOP_BUDGET", "18")
    monkeypatch.setenv("TM_AGENT_LOOP_LEDGER_DB", str(db))
    calls = {"post": 0}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{"id": "c1", "type": "function", "function": {"name": "itinerary", "arguments": "{}"}}]}}], "usage": {"total_tokens": 7}}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            assert kwargs.get("transport") is not None and getattr(kwargs["transport"], "_retries", 0) == 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            calls["post"] += 1
            return FakeResponse()

    monkeypatch.setattr("app.agents.loop.transport.httpx.Client", FakeClient)
    monkeypatch.setattr("app.agents.loop.transport.transmit", lambda *args, **kwargs: None)
    turn = begin_turn(db, thread="th-test")
    assert turn == 1
    transport = ToolTransport("https://example.invalid", "unused", "qwen-plus", ledger=db, turn=turn, thread="th-test")
    messages = [{"role": "system", "content": "p"}, {"role": "user", "content": json.dumps({"text": "x", "focus": {}})}]
    tools = [{"type": "function", "function": {"name": "itinerary", "description": "d", "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}}]
    result = transport(messages=messages, tools=tools)
    assert result["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "itinerary"
    assert calls["post"] == 1 and quota(db)["total_used"] == 1
    # extra slots beyond per-turn/step rejected locally before post
    t2 = ToolTransport("https://example.invalid", "unused", "qwen-plus", ledger=db, turn=turn, thread="th-test", per_turn=1)
    with pytest.raises(Denied):
        t2(messages=messages, tools=tools)
    assert calls["post"] == 1


def test_ledger_failure_counts_and_restart_cap(tmp_path, monkeypatch):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setenv("TM_AGENT_LOOP", "1")
    monkeypatch.setenv("TM_AGENT_LOOP_LIVE", "1")
    monkeypatch.setenv("TM_AGENT_LOOP_BUDGET", "18")
    monkeypatch.setenv("TM_AGENT_LOOP_LEDGER_DB", str(db))

    class TimeoutClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            raise TimeoutError("timeout")

    monkeypatch.setattr("app.agents.loop.transport.httpx.Client", TimeoutClient)
    monkeypatch.setattr("app.agents.loop.transport.transmit", lambda *args, **kwargs: None)
    t1 = begin_turn(db, thread="a")
    transport = ToolTransport("https://example.invalid", "unused", "qwen-plus", ledger=db, turn=t1, thread="a")
    messages = [{"role": "system", "content": "p"}, {"role": "user", "content": json.dumps({"text": "x", "focus": {}})}]
    tools = [{"type": "function", "function": {"name": "itinerary", "description": "d", "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}}]
    with pytest.raises(TimeoutError):
        transport(messages=messages, tools=tools)
    # Failed attempt stays counted, and a fresh transport (simulated restart) cannot reuse slot 1.
    assert quota(db)["total_used"] == 1
    restarted = ToolTransport("https://example.invalid", "unused", "qwen-plus", ledger=db, turn=t1, thread="a")
    with pytest.raises(Denied):
        restarted(messages=messages, tools=tools)
    assert quota(db)["total_used"] == 1
    t2 = begin_turn(db, thread="a")
    t3 = begin_turn(db, thread="a")
    assert (t1, t2, t3) == (1, 2, 3)
    with pytest.raises(Denied):
        begin_turn(db, thread="a")
    with pytest.raises(Denied):
        reserve(db, turn=1, step=2, model="qwen-flash", authorized=True)
