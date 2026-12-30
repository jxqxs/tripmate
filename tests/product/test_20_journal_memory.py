"""V3-1：记忆字段、检索视图、撤销、记录开关与发生日拆分。"""
import os
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.ai.transport import FixtureTransport
from app.journal.moments import apply_changes, split_events
from app.main import create_app
from app.services.accounts import provision_user

ZONE = ZoneInfo("Asia/Shanghai")


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _headers(csrf: str, key: str | None = None) -> dict[str, str]:
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


def _login(app, username: str, password: str = "jia-pass"):
    owner_id = provision_user(app.state.runtime.engine, username, password)
    client = TestClient(app)
    session = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert session.status_code == 200, session.text
    return client, session.json()["csrf_token"], owner_id


def _trip(client, csrf: str) -> str:
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "苏州河一日"})
    assert created.status_code in {200, 201}, created.text
    return created.json()["trip_id"]


def test_recall_views_and_search():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf, _owner = _login(app, f"mem-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        wrote = client.post(
            f"/api/v1/trips/{trip_id}/journal/moments",
            headers=_headers(csrf),
            json={"text": "苏州河很美。"},
        )
        assert wrote.status_code == 200, wrote.text
        timeline = client.get(f"/api/v1/trips/{trip_id}/journal/moments", params={"view": "timeline"})
        assert timeline.status_code == 200, timeline.text
        assert timeline.json()["items"][0]["summary"]
        assert timeline.json()["items"][0]["status"] == "opinion"
        details = client.get(f"/api/v1/trips/{trip_id}/journal/moments", params={"view": "details", "ids": "m1"})
        assert details.status_code == 200, details.text
        assert "苏州河很美" in details.json()["items"][0]["quote"]
        hit = client.get(f"/api/v1/trips/{trip_id}/journal/moments", params={"view": "search", "q": "苏州河"})
        assert len(hit.json()["items"]) == 1
        miss = client.get(f"/api/v1/trips/{trip_id}/journal/moments", params={"view": "search", "q": "外滩"})
        assert miss.json()["items"] == []
        manage = client.get(f"/api/v1/trips/{trip_id}/journal/moments", params={"view": "manage"})
        assert manage.json()["items"][0]["id"] == "m1"
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_capture_off_skips_chat_but_keeps_existing():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf, _owner = _login(app, f"mem-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        client.post(f"/api/v1/trips/{trip_id}/journal/moments", headers=_headers(csrf), json={"text": "苏州河很美。"})
        off = client.post(
            f"/api/v1/trips/{trip_id}/journal/capture",
            headers=_headers(csrf),
            json={"enabled": False},
        )
        assert off.status_code == 200, off.text
        assert off.json()["enabled"] is False
        talked = client.post(
            "/api/v1/turns",
            headers=_headers(csrf),
            json={"text": "桥边坐了一会儿", "persona": "gentle", "trip_id": trip_id},
        )
        assert talked.status_code == 200, talked.text
        items = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert len(items) == 1
        assert "苏州河" in items[0]["quote"]
        kept = client.get(f"/api/v1/trips/{trip_id}/journal/capture")
        assert kept.json()["enabled"] is False
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_undo_last_chat_record():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf, _owner = _login(app, f"mem-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        talked = client.post(
            "/api/v1/turns",
            headers=_headers(csrf),
            json={"text": "苏州河很美", "persona": "gentle", "trip_id": trip_id},
        )
        assert talked.status_code == 200, talked.text
        assert talked.json()["action"] == "journal.record"
        before = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert len(before) == 1
        undone = client.post(f"/api/v1/trips/{trip_id}/journal/moments/undo", headers=_headers(csrf))
        assert undone.status_code == 200, undone.text
        after = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert after == []
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_same_source_does_not_duplicate():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf, owner_id = _login(app, f"mem-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        owner = app.state.runtime
        first = apply_changes(
            owner,
            owner_id,
            uuid.UUID(trip_id),
            "苏州河很美。",
            [{"action": "add", "target": "", "expected_version": 0, "node": "", "status": "opinion", "kind": "feeling", "quote": "苏州河很美。"}],
            source_id="turn-1",
        )
        second = apply_changes(
            owner,
            owner_id,
            uuid.UUID(trip_id),
            "苏州河很美。",
            [{"action": "add", "target": "", "expected_version": 0, "node": "", "status": "opinion", "kind": "feeling", "quote": "苏州河很美。"}],
            source_id="turn-1",
        )
        assert first["items"][0]["id"] == "m1"
        assert second.get("replayed") is True
        items = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert len(items) == 1
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_today_and_tomorrow_split_days():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    now = datetime(2026, 12, 22, 15, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    try:
        events = split_events(app.state.runtime, "今天去了苏州河。明天打算去外滩。")
        assert events[0]["day"] == "2026-12-22"
        assert events[0]["status"] == "experienced"
        assert events[1]["day"] == "2026-12-23"
        assert events[1]["status"] == "planned"
        client, csrf, _owner = _login(app, f"mem-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        wrote = client.post(
            f"/api/v1/trips/{trip_id}/journal/moments",
            headers=_headers(csrf),
            json={"text": "今天去了苏州河。明天打算去外滩。"},
        )
        assert wrote.status_code == 200, wrote.text
        items = client.get(f"/api/v1/trips/{trip_id}/journal/moments", params={"view": "manage"}).json()["items"]
        days = {item["quote"]: item["day"] for item in items}
        assert days["今天去了苏州河。"] == "2026-12-22"
        assert days["明天打算去外滩。"] == "2026-12-23"
        usable = client.get(f"/api/v1/trips/{trip_id}/journal/moments", params={"view": "timeline"}).json()["items"]
        assert len(usable) == 1
        made = client.post(
            f"/api/v1/trips/{trip_id}/journal/book",
            headers=_headers(csrf),
            json={"text": "给这趟旅行做本手账", "may_generate": True},
        )
        assert made.status_code == 200, made.text
        original = made.json()["book"]["pages"][0]["compose"]["sections"][0]["originalText"]
        assert "苏州河" in original
        assert "外滩" not in original
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_pin_survives_and_quote_must_match_source():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf, owner_id = _login(app, f"mem-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        wrote = client.post(
            f"/api/v1/trips/{trip_id}/journal/moments",
            headers=_headers(csrf),
            json={"text": "苏州河很美。", "pin": True},
        )
        assert wrote.status_code == 200, wrote.text
        pinned = client.post(
            f"/api/v1/trips/{trip_id}/journal/moments/m1/pin",
            headers=_headers(csrf),
            json={"pinned": True},
        )
        assert pinned.status_code == 200, pinned.text
        assert pinned.json()["item"]["pinned"] is True
        from app.services.trips import TripError

        try:
            apply_changes(
                app.state.runtime,
                owner_id,
                uuid.UUID(trip_id),
                "苏州河很美。",
                [{"action": "add", "target": "", "expected_version": 0, "node": "", "status": "opinion", "kind": "feeling", "quote": "外滩很美。"}],
                source_id="bad-quote",
            )
            raise AssertionError("should reject quote not in source")
        except TripError as exc:
            assert exc.code == "QUOTE_MISMATCH"
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()
