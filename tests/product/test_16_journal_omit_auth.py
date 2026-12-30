"""手账素材授权：聊天移出和记录页移出走同一套状态。"""
import os
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.ai.transport import FixtureTransport
from app.journal.moments import omit_moments
from app.main import create_app
from app.services.accounts import provision_user
from app.services.trips import bind_user

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / "document" / ".env", override=False)
ZONE = ZoneInfo("Asia/Shanghai")
CLOCK = {"now": datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)}
NOTE = "武康路有一扇蓝窗，窗台上有一盆薄荷。"
OMIT = "把蓝窗那条从手账里移出，旅行小记留着。"
GENERATE = "把这两天做成一本手账，昨天和今天各一页，先用纸张风格，不用生成背景。"


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _headers(csrf: str, key: str | None = None) -> dict[str, str]:
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


def _app():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    app.state.runtime.clock = lambda: CLOCK["now"]
    return app


def _login(app, username: str, password: str = "jia-pass"):
    owner_id = provision_user(app.state.runtime.engine, username, password)
    client = TestClient(app)
    session = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert session.status_code == 200, session.text
    return client, session.json()["csrf_token"], owner_id


def _turn(client, csrf: str, spoken: str, trip_id: str) -> dict:
    turned = client.post("/api/v1/turns", headers=_headers(csrf), json={"text": spoken, "persona": "gentle", "trip_id": trip_id})
    assert turned.status_code == 200, turned.text
    return turned.json()


def _plan() -> dict:
    return {
        "city": "上海",
        "party_size": 2,
        "budget_fen": 120000,
        "days": 2,
        "dates": ["2026-10-03", "2026-10-04"],
        "activities": [
            {"id": "river", "name": "苏州河", "place": "苏州河", "day": 1, "start": "10:00", "end": "12:00", "status": "visited", "locked": False, "reservation": False, "cost_slot": None},
            {"id": "book", "name": "旧书店", "place": "旧书店", "day": 2, "start": "13:30", "end": "15:00", "status": "visited", "locked": False, "reservation": False, "cost_slot": None},
        ],
        "costs": [],
    }


def _complete_one(client, csrf: str, trip_id: str) -> str:
    suggested = client.post(
        "/api/v1/quests/suggest",
        headers=_headers(csrf),
        json={"mode": "game", "trigger": "user_request", "trip_id": trip_id, "context": {"scene": "street", "minutes": 30, "remaining_min": 30}},
    )
    assert suggested.status_code == 200, suggested.text
    quest_id = suggested.json()["quest_id"]
    client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "accept"})
    done = client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
    assert done.status_code == 200, done.text
    return quest_id


def _seed_inbook(client, csrf: str) -> tuple[str, str]:
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "上海 · 蓝窗"})
    assert created.status_code in {200, 201}, created.text
    trip_id = created.json()["trip_id"]
    planned = client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"plan": _plan()})
    assert planned.status_code == 200, planned.text
    client.post(f"/api/v1/trips/{trip_id}/journal/moments", headers=_headers(csrf), json={"text": "昨天桥下的水一晃一晃。"})
    client.post(f"/api/v1/trips/{trip_id}/journal/moments", headers=_headers(csrf), json={"text": "今天在旧书店翻到一张旧车票，站名已经看不清了。"})
    quest_id = _complete_one(client, csrf, trip_id)
    joined = client.post(
        f"/api/v1/quests/{quest_id}/materials",
        headers=_headers(csrf),
        json={"text": NOTE, "join_journal": True, "kind": "note"},
    )
    assert joined.status_code == 200, joined.text
    generated = _turn(client, csrf, GENERATE, trip_id)
    assert generated.get("action") == "journal.generate", generated
    return trip_id, quest_id


def _quest_row(client, trip_id: str, quest_id: str) -> dict:
    records = client.get(f"/api/v1/trips/{trip_id}/records").json()["items"]
    return next(item for item in records if item.get("id") == quest_id)


def _material_state(app, owner_id, quest_id: str) -> dict:
    with app.state.runtime.engine.begin() as conn:
        bind_user(conn, owner_id, app.state.runtime.environment)
        row = conn.execute(
            text(
                """
                SELECT id, body, allowed_for_journal, revoked_at
                FROM app.quest_materials
                WHERE quest_id = :quest
                ORDER BY created_at
                """
            ),
            {"quest": quest_id},
        ).mappings().all()
        quest = conn.execute(text("SELECT state FROM app.quests WHERE id = :id"), {"id": quest_id}).mappings().first()
    return {"rows": [dict(item) for item in row], "state": quest["state"] if quest else ""}


def _street(client) -> str:
    badges = client.get("/api/v1/badges", params={"mode": "game"}).json()
    street = next(item for item in badges["catalog"] if item.get("rule_id") == "street_observer")
    return street["progress"]


def test_chat_omit_and_records_omit_share_authorization():
    CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
    app = _app()
    try:
        client, csrf, owner_id = _login(app, f"omit-{uuid.uuid4().hex[:8]}")
        trip_id, quest_id = _seed_inbook(client, csrf)
        before = _quest_row(client, trip_id, quest_id)
        assert before["in_journal"] is True
        assert NOTE in (before.get("text") or "")
        assert before.get("fragment")
        joined_state = _material_state(app, owner_id, quest_id)
        assert len(joined_state["rows"]) == 1
        assert joined_state["rows"][0]["allowed_for_journal"] is True
        assert joined_state["rows"][0]["revoked_at"] is None

        omitted = _turn(client, csrf, OMIT, trip_id)
        assert omitted.get("action") == "journal.omit"
        assert "移出" in str(omitted.get("text") or "")
        assert "没有找到" not in str(omitted.get("text") or "")
        after_chat = _quest_row(client, trip_id, quest_id)
        chat_db = _material_state(app, owner_id, quest_id)
        assert after_chat["state"] == "done"
        assert NOTE in (after_chat.get("text") or "")
        assert after_chat["in_journal"] is False
        assert after_chat.get("fragment") in (None, {})
        assert chat_db["rows"][0]["allowed_for_journal"] is False
        assert chat_db["rows"][0]["revoked_at"] is None
        recalled = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert all(NOTE not in str(item.get("quote") or "") for item in recalled)

        again = _turn(client, csrf, OMIT, trip_id)
        assert again.get("action") == "journal.omit"
        assert "没有找到" not in str(again.get("text") or "")
        repeat_db = _material_state(app, owner_id, quest_id)
        assert len(repeat_db["rows"]) == 1
        assert repeat_db["rows"][0]["allowed_for_journal"] is False
        assert repeat_db["rows"][0]["revoked_at"] is None

        rejoined = client.post(
            f"/api/v1/quests/{quest_id}/materials",
            headers=_headers(csrf),
            json={"text": NOTE, "join_journal": True, "kind": "note"},
        )
        assert rejoined.status_code == 200, rejoined.text
        assert rejoined.json()["joined"] is True
        rejoin_db = _material_state(app, owner_id, quest_id)
        assert len(rejoin_db["rows"]) == 1
        assert rejoin_db["rows"][0]["allowed_for_journal"] is True
        assert rejoin_db["rows"][0]["revoked_at"] is None
        after_rejoin = _quest_row(client, trip_id, quest_id)
        assert after_rejoin["in_journal"] is True
        recalled_again = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert any(NOTE in str(item.get("quote") or "") for item in recalled_again)

        revoked = client.post(f"/api/v1/quests/{quest_id}/materials/revoke", headers=_headers(csrf))
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["joined"] is False
        after_page = _quest_row(client, trip_id, quest_id)
        page_db = _material_state(app, owner_id, quest_id)
        assert after_page["state"] == "done"
        assert NOTE in (after_page.get("text") or "")
        assert after_page["in_journal"] is False
        assert page_db["rows"][0]["allowed_for_journal"] is False
        assert page_db["rows"][0]["revoked_at"] is None

        regenerated = _turn(client, csrf, GENERATE, trip_id)
        book = (regenerated.get("journal") or {}).get("book") or {}
        pages = book.get("pages") or []
        blob = " ".join(
            str(section.get("originalText") or section.get("content") or "")
            for page in pages
            for section in ((page.get("compose") or {}).get("sections") or page.get("sections") or [])
        )
        blob += " " + " ".join(str(page.get("title") or "") for page in pages)
        assert NOTE not in blob
        assert "薄荷" not in blob
        after_regen = _quest_row(client, trip_id, quest_id)
        assert after_regen["in_journal"] is False
        assert NOTE in (after_regen.get("text") or "")
        recalled_regen = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        assert all(NOTE not in str(item.get("quote") or "") for item in recalled_regen)
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_relogin_keeps_omitted_authorization():
    CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
    app = _app()
    username = f"omitrel-{uuid.uuid4().hex[:8]}"
    try:
        client, csrf, owner_id = _login(app, username)
        trip_id, quest_id = _seed_inbook(client, csrf)
        _turn(client, csrf, OMIT, trip_id)
        client.delete("/api/v1/sessions/current", headers=_headers(csrf))
        again = TestClient(app)
        session = again.post("/api/v1/sessions", json={"username": username, "password": "jia-pass"})
        assert session.status_code == 200, session.text
        row = _quest_row(again, trip_id, quest_id)
        assert row["in_journal"] is False
        assert NOTE in (row.get("text") or "")
        assert row["state"] == "done"
        db = _material_state(app, owner_id, quest_id)
        assert db["rows"][0]["allowed_for_journal"] is False
        assert db["rows"][0]["revoked_at"] is None
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_historical_omit_without_authorization_is_healed():
    CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
    app = _app()
    try:
        client, csrf, owner_id = _login(app, f"omithist-{uuid.uuid4().hex[:8]}")
        trip_id, quest_id = _seed_inbook(client, csrf)
        omit_moments(app.state.runtime, owner_id, trip_id, "蓝窗")
        stale = _material_state(app, owner_id, quest_id)
        assert stale["rows"][0]["allowed_for_journal"] is True
        healed = _turn(client, csrf, OMIT, trip_id)
        assert healed.get("action") == "journal.omit"
        assert "没有找到" not in str(healed.get("text") or "")
        row = _quest_row(client, trip_id, quest_id)
        db = _material_state(app, owner_id, quest_id)
        assert NOTE in (row.get("text") or "")
        assert row["in_journal"] is False
        assert db["rows"][0]["allowed_for_journal"] is False
        assert db["rows"][0]["revoked_at"] is None
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_forget_record_still_hides_note_and_drops_badge():
    CLOCK["now"] = datetime(2026, 10, 1, 16, 0, tzinfo=ZONE)
    app = _app()
    try:
        client, csrf, owner_id = _login(app, f"omitfg-{uuid.uuid4().hex[:8]}")
        created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "上海 · 蓝窗"})
        trip_id = created.json()["trip_id"]
        client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"plan": _plan()})
        last = ""
        seen = []
        for day in range(4):
            CLOCK["now"] = datetime(2026, 10, 1, 16, 0, tzinfo=ZONE) + timedelta(days=day)
            for _slot in range(2):
                if len(seen) >= 5:
                    break
                suggested = client.post(
                    "/api/v1/quests/suggest",
                    headers=_headers(csrf),
                    json={"mode": "game", "trigger": "user_request", "trip_id": trip_id, "context": {"scene": "street", "minutes": 30, "remaining_min": 30}},
                )
                quest_id = suggested.json().get("quest_id")
                if not quest_id:
                    continue
                client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "accept"})
                client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
                seen.append(quest_id)
                last = quest_id
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
        assert len(seen) == 5
        client.post(
            f"/api/v1/quests/{last}/materials",
            headers=_headers(csrf),
            json={"text": NOTE, "join_journal": True, "kind": "note"},
        )
        client.post(f"/api/v1/quests/{last}/materials/revoke", headers=_headers(csrf))
        assert _street(client) == "5/5"
        row = _quest_row(client, trip_id, last)
        assert NOTE in (row.get("text") or "")
        forgotten = client.post(f"/api/v1/quests/{last}/actions", headers=_headers(csrf), json={"action": "forget"})
        assert forgotten.status_code == 200, forgotten.text
        records = client.get(f"/api/v1/trips/{trip_id}/records").json()["items"]
        assert all(item.get("id") != last for item in records)
        assert _street(client) == "4/5"
        db = _material_state(app, owner_id, last)
        assert db["rows"][0]["revoked_at"] is not None
        assert db["state"] == "cancelled"
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()
