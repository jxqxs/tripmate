"""V3-2：journal_record / journal_recall / journal_generate 工具循环。"""
import os
import uuid

from fastapi.testclient import TestClient

from app.ai.transport import FixtureTransport
from app.journal.tools import validate_call
from app.main import create_app
from app.services.accounts import provision_user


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


def _trip(client, csrf: str) -> str:
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "苏州河一日"})
    assert created.status_code in {200, 201}, created.text
    return created.json()["trip_id"]


def test_validate_rejects_extra_and_unknown_tool():
    try:
        validate_call("journal_record", {"changes": [], "user_id": "other"})
        raise AssertionError("empty changes should fail")
    except ValueError:
        pass
    try:
        validate_call("journal_generate", {"mode": "auto", "trip_id": "x"})
        raise AssertionError("extra field should fail")
    except ValueError:
        pass
    cleaned = validate_call("journal_generate", {"mode": "auto"})
    assert cleaned == {"mode": "auto"}


def test_chat_loop_records_then_generates():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"tool-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        turned = client.post(
            "/api/v1/turns",
            headers=_headers(csrf),
            json={"text": "苏州河很美。给这趟旅行做本手账", "persona": "gentle", "trip_id": trip_id},
        )
        assert turned.status_code == 200, turned.text
        body = turned.json()
        assert body["action"] == "journal.generate"
        names = [item["name"] for item in body.get("tool_trace") or []]
        assert names[:2] == ["journal_record", "journal_generate"]
        assert body["journal"]["book"]["page_count"] == 1
        items = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert len(items) == 1
        assert "苏州河很美" in items[0]["quote"]
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_chat_loop_records_without_generate():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"tool-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        talked = client.post(
            "/api/v1/turns",
            headers=_headers(csrf),
            json={"text": "苏州河很美", "persona": "gentle", "trip_id": trip_id},
        )
        assert talked.status_code == 200, talked.text
        body = talked.json()
        assert body["action"] == "journal.record"
        names = [item["name"] for item in body.get("tool_trace") or []]
        assert names == ["journal_record"]
        weather = client.post(
            "/api/v1/turns",
            headers=_headers(csrf),
            json={"text": "苏州河怎么去", "persona": "gentle", "trip_id": trip_id},
        )
        assert weather.status_code == 200, weather.text
        assert weather.json().get("action") != "journal.record"
        later = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert len(later) == 1
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_generate_without_may_generate_is_rejected():
    import asyncio

    from app.journal.tools import dispatch

    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        username = f"tool-{uuid.uuid4().hex[:8]}"
        owner_id = provision_user(app.state.runtime.engine, username, "jia-pass")
        client = TestClient(app)
        session = client.post("/api/v1/sessions", json={"username": username, "password": "jia-pass"})
        csrf = session.json()["csrf_token"]
        trip_id = _trip(client, csrf)
        client.post(f"/api/v1/trips/{trip_id}/journal/moments", headers=_headers(csrf), json={"text": "苏州河很美。"})
        ctx = {"text": "随便聊聊", "source_id": "nogen", "allow_capture": True, "may_generate": False, "generate_key": "nogen-book"}

        async def call():
            try:
                await dispatch(app.state.runtime, owner_id, uuid.UUID(trip_id), "journal_generate", {"mode": "auto"}, ctx)
            except PermissionError:
                return True
            return False

        assert asyncio.run(call()) is True
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_recall_tool_stays_on_current_trip():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"tool-{uuid.uuid4().hex[:8]}")
        trip_a = _trip(client, csrf)
        trip_b = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "另一趟"}).json()["trip_id"]
        client.post(f"/api/v1/trips/{trip_a}/journal/moments", headers=_headers(csrf), json={"text": "苏州河很美。"})
        asked = client.post(
            "/api/v1/turns",
            headers=_headers(csrf),
            json={"text": "为什么这么写", "persona": "gentle", "trip_id": trip_b},
        )
        assert asked.status_code == 200, asked.text
        recalled = asked.json().get("journal") or {}
        items = recalled.get("items") or []
        assert items == []
        here = client.post(
            "/api/v1/turns",
            headers=_headers(csrf),
            json={"text": "为什么这么写", "persona": "gentle", "trip_id": trip_a},
        )
        assert here.status_code == 200, here.text
        names = [item["name"] for item in here.json().get("tool_trace") or []]
        assert "journal_recall" in names
        quotes = " ".join(item.get("quote") or item.get("summary") or "" for item in (here.json().get("journal") or {}).get("items") or [])
        assert "苏州河" in quotes
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()
