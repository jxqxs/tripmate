"""V3 旅行记忆成书与 V4 聊天改稿、奇遇授权、成就册回归。"""
import os
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.agents.companion.skills.explorer.catalog import STREET
from app.ai.transport import FixtureTransport
from app.journal.moments import split_quotes
from app.main import create_app
from app.services.accounts import provision_user
from app.services.quests import seed_completed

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
    provision_user(app.state.runtime.engine, username, password)
    client = TestClient(app)
    session = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert session.status_code == 200, session.text
    return client, session.json()["csrf_token"]


def _trip(client, csrf: str) -> str:
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "苏州河一日"})
    assert created.status_code in {200, 201}, created.text
    return created.json()["trip_id"]


def test_split_quotes_keeps_one_line():
    assert split_quotes("苏州河很美。给这趟旅行做本手账") == ["苏州河很美。"]


def test_suzhou_one_page_book():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"story-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        made = client.post(
            f"/api/v1/trips/{trip_id}/journal/book",
            headers=_headers(csrf),
            json={"text": "苏州河很美。给这趟旅行做本手账", "may_generate": True},
        )
        assert made.status_code == 200, made.text
        body = made.json()
        book = body["book"]
        assert book["page_count"] == 1
        page = book["pages"][0]["compose"]
        assert page["version"] == 3
        assert "苏州河" in (page["pageTitle"] + page["sections"][0]["originalText"])
        assert page["sections"][0]["originalText"].startswith("苏州河很美")
        moments = client.get(f"/api/v1/trips/{trip_id}/journal/moments")
        assert moments.status_code == 200, moments.text
        assert len(moments.json()["items"]) == 1
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_two_facts_one_message():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"story-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        made = client.post(
            f"/api/v1/trips/{trip_id}/journal/book",
            headers=_headers(csrf),
            json={"text": "今天去了苏州河，风很轻。后来在桥边坐了一会儿。给这趟旅行做本手账", "may_generate": True},
        )
        assert made.status_code == 200, made.text
        items = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert len(items) == 2
        quotes = " ".join(item["quote"] for item in items)
        assert "苏州河" in quotes
        assert "桥边" in quotes
        assert made.json()["book"]["page_count"] >= 2
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_memory_isolation():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client_a, csrf_a = _login(app, f"story-a-{uuid.uuid4().hex[:8]}")
        client_b, csrf_b = _login(app, f"story-b-{uuid.uuid4().hex[:8]}")
        trip_a = _trip(client_a, csrf_a)
        trip_b = _trip(client_b, csrf_b)
        wrote = client_a.post(
            f"/api/v1/trips/{trip_a}/journal/moments",
            headers=_headers(csrf_a),
            json={"text": "苏州河很美。"},
        )
        assert wrote.status_code == 200, wrote.text
        stolen = client_b.get(f"/api/v1/trips/{trip_a}/journal/moments")
        assert stolen.status_code == 404
        own = client_b.get(f"/api/v1/trips/{trip_b}/journal/moments")
        assert own.status_code == 200
        assert own.json()["items"] == []
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_two_day_three_pages():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"story-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        client.post(f"/api/v1/trips/{trip_id}/journal/moments", headers=_headers(csrf), json={"text": "第一天傍晚走到苏州河。"})
        client.post(f"/api/v1/trips/{trip_id}/journal/moments", headers=_headers(csrf), json={"text": "桥边的风比岸上硬。"})
        client.post(f"/api/v1/trips/{trip_id}/journal/moments", headers=_headers(csrf), json={"text": "第二天早上又去看了一眼河。"})
        made = client.post(
            f"/api/v1/trips/{trip_id}/journal/book",
            headers=_headers(csrf),
            json={"text": "给这趟旅行做本手账", "may_generate": True},
        )
        assert made.status_code == 200, made.text
        assert made.json()["book"]["page_count"] == 3
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_chat_patch_keeps_facts():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"story-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        made = client.post(
            f"/api/v1/trips/{trip_id}/journal/book",
            headers=_headers(csrf),
            json={"text": "苏州河很美。给这趟旅行做本手账"},
        )
        journal_id = made.json()["journal_id"]
        original = made.json()["book"]["pages"][0]["compose"]["sections"][0]["originalText"]
        preview = client.post(
            f"/api/v1/journals/{journal_id}/patch-preview",
            headers=_headers(csrf),
            json={"text": "把第一页写短一点"},
        )
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert body["facts_unchanged"] is True
        assert body["before"]["originalText"] == original
        assert body["after"]["originalText"] == original
        applied = client.post(
            f"/api/v1/journals/{journal_id}/patch-apply",
            headers={**_headers(csrf), "If-Match": f'"{made.json()["revision"]}"'},
            json={"preview": body},
        )
        assert applied.status_code == 200, applied.text
        section = applied.json()["compose"]["sections"][0]
        assert section["originalText"] == original
        assert section["content"] != original or len(section["content"]) <= len(original)
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_quest_complete_does_not_join_journal():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"story-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        suggested = client.post(
            "/api/v1/quests/suggest",
            headers=_headers(csrf),
            json={
                "mode": "light",
                "trigger": "user_request",
                "trip_id": trip_id,
                "context": {"scene": "cafe", "remaining_min": 30, "travel_min": 0, "energy": "high", "evidence": {"ordered_drink": True, "place_confirmed": True}},
            },
        )
        assert suggested.status_code == 200, suggested.text
        quest_id = suggested.json()["quest_id"]
        taken = client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "accept"})
        assert taken.status_code == 200, taken.text
        done = client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
        assert done.status_code == 200, done.text
        skipped = client.post(
            f"/api/v1/quests/{quest_id}/materials",
            headers=_headers(csrf),
            json={"text": "桂花香", "join_journal": False},
        )
        assert skipped.json()["joined"] is False
        assert skipped.json()["items"] == []
        moments = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert moments == []
        joined = client.post(
            f"/api/v1/quests/{quest_id}/materials",
            headers=_headers(csrf),
            json={"text": "桂花香还在齿间。", "join_journal": True, "kind": "note"},
        )
        assert joined.status_code == 200, joined.text
        assert joined.json()["joined"] is True
        stored = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert any("桂花" in item["quote"] for item in stored)
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_badge_wall_four_to_five_then_forget():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    username = f"story-{uuid.uuid4().hex[:8]}"
    owner_id = provision_user(app.state.runtime.engine, username, "jia-pass")
    now = datetime(2026, 12, 22, 15, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    try:
        past = now - timedelta(days=8)
        for template_id, _theme, _prompt in STREET[:4]:
            seed_completed(app.state.runtime, owner_id, template_id, past)
        with TestClient(app) as client:
            session = client.post("/api/v1/sessions", json={"username": username, "password": "jia-pass"})
            csrf = session.json()["csrf_token"]
            wall = client.get("/api/v1/badges", params={"mode": "game"})
            assert wall.status_code == 200, wall.text
            camera = next(item for item in wall.json()["catalog"] if item["id"] == "camera")
            assert camera["progress"] == "4/5"
            assert camera["earned"] is False
            suggested = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={
                    "mode": "game",
                    "trigger": "user_request",
                    "context": {"scene": "street", "remaining_min": 30, "travel_min": 0, "energy": "high", "evidence": {"place_confirmed": True}},
                },
            )
            quest_id = suggested.json()["quest_id"]
            client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "accept"})
            done = client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
            assert done.status_code == 200, done.text
            lit = client.get("/api/v1/badges", params={"mode": "game"}).json()
            camera = next(item for item in lit["catalog"] if item["id"] == "camera")
            assert camera["progress"] == "5/5"
            assert camera["earned"] is True
            forgotten = client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "forget"})
            assert forgotten.status_code == 200, forgotten.text
            after = client.get("/api/v1/badges", params={"mode": "game"}).json()
            camera = next(item for item in after["catalog"] if item["id"] == "camera")
            assert camera["progress"] == "4/5"
            assert camera["earned"] is False
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_chat_records_then_generate_from_memory():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"story-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        talked = client.post(
            "/api/v1/turns",
            headers=_headers(csrf),
            json={"text": "苏州河很美", "persona": "gentle", "trip_id": trip_id},
        )
        assert talked.status_code == 200, talked.text
        assert talked.json()["action"] == "journal.record"
        items = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert len(items) == 1
        assert "苏州河很美" in items[0]["quote"]
        weather = client.post(
            "/api/v1/turns",
            headers=_headers(csrf),
            json={"text": "苏州河怎么去", "persona": "gentle", "trip_id": trip_id},
        )
        assert weather.status_code == 200, weather.text
        assert weather.json().get("action") != "journal.record"
        later = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert len(later) == 1
        made = client.post(
            f"/api/v1/trips/{trip_id}/journal/book",
            headers=_headers(csrf),
            json={"text": "给这趟旅行做本手账", "may_generate": True},
        )
        assert made.status_code == 200, made.text
        assert made.json()["book"]["page_count"] == 1
        assert "苏州河" in made.json()["book"]["pages"][0]["compose"]["sections"][0]["originalText"]
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_turn_generate_attaches_book():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"story-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        turned = client.post(
            "/api/v1/turns",
            headers=_headers(csrf),
            json={"text": "苏州河很美。给这趟旅行做本手账", "persona": "gentle", "trip_id": trip_id},
        )
        assert turned.status_code == 200, turned.text
        body = turned.json()
        assert body["action"] == "journal.generate"
        assert body["journal"]["book"]["page_count"] == 1
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()
