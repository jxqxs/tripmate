"""M11 R2 第一批：账号隔离与指令误写入。原句来自复测表，不按题号分支。"""
import os
import uuid
from pathlib import Path

from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.ai.transport import FixtureTransport
from app.journal.book import companion_route
from app.journal.capture import local_capture
from app.main import create_app
from app.services.accounts import provision_user

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / "document" / ".env", override=False)

S06 = "今晚江边看夜景那一站，往后挪一个钟头。"
S11 = "把这两天做成一本手账，昨天和今天各一页，先用纸张风格，不用生成背景。"
S15 = "撤销刚才对手账的修改。"
M03 = "行程先不改，手账用新的。"
M07 = "把外滩挪到晚上七点，第二页先别动。"
N32 = "我只是问问怎么改第二页，先别改。"
N39 = "外滩改到晚上七点，手账先不要动。"
TICKET = "我刚在书店翻到一张旧车票。记下这句话，然后用它做一本手账。"
OMIT = "把蓝窗那条从手账里移出，旅行小记留着。"
KEEP_TICKET = "把第二页写短一点，旧车票别删了。"


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _headers(csrf: str, key: str | None = None) -> dict[str, str]:
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


def _login(app, username: str, password: str = "jia-pass"):
    provision_user(app.state.runtime.engine, username, password)
    client = TestClient(app)
    session = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert session.status_code == 200, session.text
    return client, session.json()["csrf_token"]


def _trip(client, csrf: str, title: str = "上海两日") -> str:
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": title})
    assert created.status_code in {200, 201}, created.text
    return created.json()["trip_id"]


def _moments(client, trip_id: str) -> list[dict]:
    body = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()
    return body.get("items") or []


def _quotes(client, trip_id: str) -> list[str]:
    return [str(item.get("quote") or "") for item in _moments(client, trip_id)]


def _turn(client, csrf: str, trip_id: str, text: str) -> dict:
    turned = client.post(
        "/api/v1/turns",
        headers=_headers(csrf),
        json={"text": text, "persona": "gentle", "trip_id": trip_id},
    )
    assert turned.status_code == 200, turned.text
    return turned.json()


def test_local_capture_skips_control_sentences_and_keeps_facts():
    assert local_capture(S06) == []
    assert local_capture(S11) == []
    assert local_capture(S15) == []
    assert local_capture(M03) == []
    assert local_capture(M07) == []
    assert local_capture(N32) == []
    assert local_capture(N39) == []
    assert local_capture(OMIT) == []
    ticket = local_capture(TICKET)
    assert len(ticket) == 1
    assert "旧车票" in ticket[0]
    assert "记下这句话" not in ticket[0]
    assert "做一本手账" not in ticket[0]
    kept = local_capture("苏州河很美")
    assert kept and "苏州河很美" in kept[0]
    riverside = local_capture("我刚在河边坐了一会儿，先记下来，再帮我做本手账。")
    assert riverside and "河边坐了一会儿" in riverside[0]
    assert all("做本手账" not in item and "先记下来" not in item for item in riverside)
    assert local_capture("今晚最后一个游览项目晚半小时吧。") == []
    assert local_capture("这本手账为什么写到旧车票？给我看原话。") == []
    assert local_capture("七点去外滩会不会晚？不要动计划。") == []
    mixed = local_capture("昨天我在苏州河边走了很久，桥下的水一晃一晃。帮我记进这次旅行的手账素材。")
    assert len(mixed) == 1
    assert "苏州河边" in mixed[0]
    assert "手账素材" not in mixed[0]


def test_companion_route_scopes_negation_and_commands():
    assert companion_route(S11) == "generate"
    assert companion_route(S15) == "undo_patch"
    assert companion_route(M07) == "plan"
    assert companion_route(N39) == "plan"
    assert companion_route(N32) != "patch"
    assert companion_route(KEEP_TICKET) == "patch"
    assert companion_route("苏州河很美") == "none"
    assert companion_route("记下这句") == "record"


def test_command_turns_do_not_write_moments():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"r2a-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        client.post(
            f"/api/v1/trips/{trip_id}/journal/moments",
            headers=_headers(csrf),
            json={"text": "武康路有一扇蓝窗，窗台上有一盆薄荷。"},
        )
        before = _moments(client, trip_id)
        before_ids = [item["id"] for item in before]
        for spoken in (S06, S15, M03, M07, N32, N39):
            body = _turn(client, csrf, trip_id, spoken)
            after = _moments(client, trip_id)
            assert [item["id"] for item in after] == before_ids, spoken
            assert all(spoken not in (item.get("quote") or "") for item in after)
            assert body.get("action") != "journal.record"
        omitted = _turn(client, csrf, trip_id, OMIT)
        after_omit = _moments(client, trip_id)
        assert all(OMIT not in (item.get("quote") or "") for item in after_omit)
        assert omitted.get("action") != "journal.record"
        patch = _turn(client, csrf, trip_id, N32)
        assert patch.get("action") != "journal.patch"
        hold = _turn(client, csrf, trip_id, M07)
        assert hold.get("action") != "journal.patch"
        assert hold.get("action") != "journal.record"
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_generate_command_uses_existing_memory_without_recording_itself():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"r2g-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        client.post(
            f"/api/v1/trips/{trip_id}/journal/moments",
            headers=_headers(csrf),
            json={"text": "昨天在旧书店坐了一会儿。"},
        )
        before = _quotes(client, trip_id)
        body = _turn(client, csrf, trip_id, S11)
        after = _quotes(client, trip_id)
        assert after == before
        assert all(S11 not in quote and "做成一本手账" not in quote for quote in after)
        assert body.get("action") == "journal.generate"
        assert (body.get("journal") or {}).get("book")
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_ticket_sentence_records_once_then_generates():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"r2t-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        body = _turn(client, csrf, trip_id, TICKET)
        quotes = _quotes(client, trip_id)
        assert len(quotes) == 1
        assert "旧车票" in quotes[0]
        assert "记下这句话" not in quotes[0]
        assert "做一本手账" not in quotes[0]
        assert body.get("action") == "journal.generate"
        book = (body.get("journal") or {}).get("book") or {}
        refs = []
        for page in book.get("pages") or []:
            refs.extend(page.get("refs") or [])
            for section in page.get("sections") or []:
                refs.extend(section.get("refs") or [])
        moment_id = _moments(client, trip_id)[0]["id"]
        assert moment_id in refs
        names = [item.get("name") for item in body.get("tool_trace") or []]
        assert names[:2] == ["journal_record", "journal_generate"]
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_undo_without_history_does_not_write_and_says_so():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"r2u-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        client.post(
            f"/api/v1/trips/{trip_id}/journal/moments",
            headers=_headers(csrf),
            json={"text": "昨天在旧书店坐了一会儿。"},
        )
        client.post(f"/api/v1/trips/{trip_id}/journal/book", headers=_headers(csrf), json={"text": ""})
        before = _moments(client, trip_id)
        body = _turn(client, csrf, trip_id, S15)
        after = _moments(client, trip_id)
        assert [item["id"] for item in after] == [item["id"] for item in before]
        assert body.get("action") != "journal.record"
        journal = body.get("journal") or {}
        text = str(body.get("text") or "")
        assert journal.get("error") == "NOTHING_TO_UNDO" or "无可撤销" in text or "没有可撤销" in text
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_accounts_cannot_read_each_others_trips_or_moments():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client_a, csrf_a = _login(app, f"r2aa-{uuid.uuid4().hex[:8]}")
        trip_a = _trip(client_a, csrf_a, "甲的旅行")
        marker = f"甲账号独有提示{uuid.uuid4().hex[:8]}"
        client_a.post(
            f"/api/v1/trips/{trip_a}/journal/moments",
            headers=_headers(csrf_a),
            json={"text": marker},
        )
        _turn(client_a, csrf_a, trip_a, marker)
        client_b, csrf_b = _login(app, f"r2bb-{uuid.uuid4().hex[:8]}")
        trips_b = client_b.get("/api/v1/trips").json().get("trips") or []
        assert trips_b == []
        stolen = client_b.get(f"/api/v1/trips/{trip_a}/journal/moments")
        assert stolen.status_code == 404
        stolen_trip = client_b.get(f"/api/v1/trips/{trip_a}")
        assert stolen_trip.status_code == 404
        trip_b = _trip(client_b, csrf_b, "乙的空旅行")
        quotes_b = _quotes(client_b, trip_b)
        assert marker not in "".join(quotes_b)
        listed = client_a.get("/api/v1/trips").json().get("trips") or []
        assert any(row.get("trip_id") == trip_a for row in listed)
        assert all(row.get("trip_id") != trip_b for row in listed)
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()
