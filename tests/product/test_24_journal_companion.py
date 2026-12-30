"""V4 成就隐私、来源回查、移出手账、删除预览和手账撤销。"""
import os
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.agents.companion.skills.explorer.catalog import STREET
from app.ai.transport import FixtureTransport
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


def _trip(client, csrf: str, title: str = "苏州河一日") -> str:
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": title})
    assert created.status_code in {200, 201}, created.text
    return created.json()["trip_id"]


def test_badges_hide_personal_sources():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    username = f"v4-{uuid.uuid4().hex[:8]}"
    owner_id = provision_user(app.state.runtime.engine, username, "jia-pass")
    now = datetime(2026, 12, 22, 15, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    try:
        seed_completed(app.state.runtime, owner_id, STREET[0][0], now - timedelta(days=8))
        with TestClient(app) as client:
            session = client.post("/api/v1/sessions", json={"username": username, "password": "jia-pass"})
            wall = client.get("/api/v1/badges", params={"mode": "game"})
            assert wall.status_code == 200, wall.text
            body = wall.json()
            blob = wall.text
            assert "source_refs" not in blob
            assert "sources" not in blob
            for item in body["items"]:
                assert "sources" not in item
            camera = next(item for item in body["catalog"] if item["id"] == "camera")
            assert "rule" in camera and "progress" in camera
            assert "quote" not in camera and "place" not in camera
            assert session.status_code == 200
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_street_complete_join_revoke_forget_progress():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    username = f"v4-{uuid.uuid4().hex[:8]}"
    owner_id = provision_user(app.state.runtime.engine, username, "jia-pass")
    now = datetime(2026, 12, 22, 15, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    try:
        past = now - timedelta(days=8)
        with TestClient(app) as client:
            session = client.post("/api/v1/sessions", json={"username": username, "password": "jia-pass"})
            csrf = session.json()["csrf_token"]
            trip_id = _trip(client, csrf)
            other_id = _trip(client, csrf, "另一趟没有街景")
            for template_id, _theme, _prompt in STREET[:4]:
                seed_completed(app.state.runtime, owner_id, template_id, past, trip_id)
            wall = client.get("/api/v1/badges", params={"mode": "game"}).json()
            camera = next(item for item in wall["catalog"] if item["id"] == "camera")
            assert camera["progress"] == "4/5"
            suggested = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={
                    "mode": "game",
                    "trigger": "user_request",
                    "trip_id": trip_id,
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
            records = client.get(f"/api/v1/trips/{trip_id}/records").json()["items"]
            quest_row = next(item for item in records if item["id"] == quest_id)
            assert quest_row["state"] == "done"
            assert quest_row["in_journal"] is False
            moments = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
            assert moments == []
            joined = client.post(
                f"/api/v1/quests/{quest_id}/materials",
                headers=_headers(csrf),
                json={"text": "巷口的窗还亮着。", "join_journal": True, "kind": "note"},
            )
            assert joined.status_code == 200, joined.text
            after_join = client.get("/api/v1/badges", params={"mode": "game"}).json()
            camera = next(item for item in after_join["catalog"] if item["id"] == "camera")
            assert camera["progress"] == "5/5"
            stored = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
            assert any("窗还亮着" in item["quote"] for item in stored)
            revoked = client.post(f"/api/v1/quests/{quest_id}/materials/revoke", headers=_headers(csrf))
            assert revoked.status_code == 200, revoked.text
            assert revoked.json()["joined"] is False
            still = client.get("/api/v1/badges", params={"mode": "game"}).json()
            camera = next(item for item in still["catalog"] if item["id"] == "camera")
            assert camera["progress"] == "5/5"
            hidden = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
            assert hidden == []
            preview = client.get(f"/api/v1/quests/{quest_id}/forget-preview")
            assert preview.status_code == 200, preview.text
            assert any(item["title"] == "街角观察员" and item["after"] == "4/5" for item in preview.json()["badges"])
            forgotten = client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "forget"})
            assert forgotten.status_code == 200, forgotten.text
            after = client.get("/api/v1/badges", params={"mode": "game"}).json()
            camera = next(item for item in after["catalog"] if item["id"] == "camera")
            assert camera["progress"] == "4/5"
            sourced = client.get("/api/v1/records", params={"badge_id": "camera"})
            assert sourced.status_code == 200, sourced.text
            trip_ids = [item["trip_id"] for item in sourced.json()["trips"]]
            assert trip_id in trip_ids
            assert other_id not in trip_ids
            replay = client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf, "same-complete"), json={"action": "complete"})
            assert replay.status_code in {200, 409, 422}
            again = client.get("/api/v1/badges", params={"mode": "game"}).json()
            camera = next(item for item in again["catalog"] if item["id"] == "camera")
            assert camera["progress"] == "4/5"
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_patch_preview_apply_undo_keeps_other_page():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        client, csrf = _login(app, f"v4-{uuid.uuid4().hex[:8]}")
        trip_id = _trip(client, csrf)
        made = client.post(
            f"/api/v1/trips/{trip_id}/journal/book",
            headers=_headers(csrf),
            json={"text": "苏州河很美。桥边风也软。给这趟旅行做本手账", "may_generate": True},
        )
        assert made.status_code == 200, made.text
        journal_id = made.json()["journal_id"]
        revision = made.json()["revision"]
        before_pages = made.json()["book"]["pages"]
        preview = client.post(
            f"/api/v1/journals/{journal_id}/patch-preview",
            headers=_headers(csrf),
            json={"text": "把第一页写短一点"},
        )
        assert preview.status_code == 200, preview.text
        unchanged = client.get(f"/api/v1/journals/{journal_id}").json()
        assert unchanged["revision"] == revision
        applied = client.post(
            f"/api/v1/journals/{journal_id}/patch-apply",
            headers={**_headers(csrf), "If-Match": f'"{revision}"'},
            json={"preview": preview.json()},
        )
        assert applied.status_code == 200, applied.text
        after = applied.json()
        assert after["revision"] == revision + 1
        if len(before_pages) > 1:
            assert after["book"]["pages"][1]["compose"]["sections"][0]["originalText"] == before_pages[1]["compose"]["sections"][0]["originalText"]
        undone = client.post(
            f"/api/v1/journals/{journal_id}/patch-undo",
            headers={**_headers(csrf), "If-Match": f'"{after["revision"]}"'},
        )
        assert undone.status_code == 200, undone.text
        restored = undone.json()
        assert restored["book"]["pages"][0]["compose"]["sections"][0]["content"] == before_pages[0]["compose"]["sections"][0]["content"]
        assert restored["book"]["pages"][0]["compose"]["sections"][0]["originalText"] == before_pages[0]["compose"]["sections"][0]["originalText"]
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()
