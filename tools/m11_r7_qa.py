"""R7 虚构 QA 初态。每次新建活动和来源编号，不写入系统提示词。"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.ai.transport import FixtureTransport
from app.core.net import external_requests
from app.main import create_app
from app.services.accounts import provision_user
from app.services.trips import bind_user

ZONE = ZoneInfo("Asia/Shanghai")
CLOCK = {"now": datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)}
TICKET = "今天在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。"
MINT = "窗边有一盆还没授权的植物。"
MINT_NATURAL = "推开蓝窗，薄荷的清香跟着风进了屋。"


def headers(csrf: str, key: str | None = None) -> dict[str, str]:
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


def plan_body(*, travel: int, walk_id: str, return_id: str, swap: bool) -> dict:
    walk = {
        "id": walk_id,
        "name": "河岸散步",
        "place": "河岸",
        "day": 1,
        "start": "18:00",
        "end": "18:30",
        "status": "planned",
        "locked": False,
        "reservation": False,
        "cost_slot": None,
    }
    locked = {
        "id": return_id,
        "name": "锁定返程",
        "place": "车站",
        "day": 1,
        "start": "20:30",
        "end": "21:00",
        "status": "confirmed",
        "locked": True,
        "reservation": True,
        "cost_slot": None,
        "travel_min": travel,
        "buffer_min": 15,
    }
    activities = [locked, walk] if swap else [walk, locked]
    return {
        "city": "上海",
        "party_size": 1,
        "budget_fen": 80000,
        "days": 1,
        "dates": ["2026-10-04"],
        "activities": activities,
        "costs": [],
    }


class QaApp:
    def __init__(self) -> None:
        env = dict(os.environ)
        env["TM_STAGE"] = "M11"
        env["TM_PROFILE"] = "fixture"
        env["TM_ENVIRONMENT"] = "fixture"
        env.pop("TM_AGENT_LOOP_LIVE", None)
        self.app = create_app(env=env, use_dotenv=False, transport=FixtureTransport())
        self.app.state.runtime.clock = lambda: CLOCK["now"]
        self.client = TestClient(self.app)
        self.external_before = external_requests

    def close(self) -> None:
        self.app.state.runtime.pool.close()
        self.app.state.runtime.engine.dispose()

    def provision(self, prefix: str = "r7") -> tuple[str, str, uuid.UUID]:
        username = f"{prefix}-{uuid.uuid4().hex[:8]}"
        password = uuid.uuid4().hex
        owner_id = provision_user(self.app.state.runtime.engine, username, password)
        return username, password, owner_id

    def login(self, username: str, password: str) -> str:
        response = self.client.post("/api/v1/sessions", json={"username": username, "password": password})
        if response.status_code != 200:
            raise RuntimeError("login failed")
        return response.json()["csrf_token"]

    def seed(self, csrf: str, owner_id: uuid.UUID, *, travel: int = 20, swap: bool = False, mint_text: str = MINT) -> dict:
        created = self.client.post("/api/v1/trips", headers=headers(csrf), json={"title": "虚构河岸"})
        trip_id = created.json()["trip_id"]
        walk_id = "w" + uuid.uuid4().hex[:10]
        return_id = "r" + uuid.uuid4().hex[:10]
        planned = self.client.post(
            f"/api/v1/trips/{trip_id}/plan",
            headers=headers(csrf),
            json={"plan": plan_body(travel=travel, walk_id=walk_id, return_id=return_id, swap=swap)},
        )
        if planned.status_code != 200:
            raise RuntimeError("plan seed failed")
        saved = self.client.post(
            f"/api/v1/trips/{trip_id}/journal/moments",
            headers=headers(csrf),
            json={"text": TICKET, "keep_whole": True},
        )
        if saved.status_code != 200:
            raise RuntimeError("ticket seed failed")
        quest_id = self._window(csrf, trip_id)
        self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=headers(csrf), json={"action": "complete"})
        kept = self.client.post(
            f"/api/v1/quests/{quest_id}/materials",
            headers=headers(csrf),
            json={"text": mint_text, "join_journal": False, "keep_note": True, "kind": "note"},
        )
        if kept.status_code != 200:
            raise RuntimeError("mint seed failed")
        runtime = self.app.state.runtime
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            conn.execute(
                text("UPDATE app.journal_moments SET place = :place WHERE trip_id = :trip AND quote = :quote"),
                {"place": "旧车票", "trip": trip_id, "quote": TICKET},
            )
            payload = conn.execute(text("SELECT payload FROM app.quests WHERE id = :id"), {"id": quest_id}).scalar_one()
            if isinstance(payload, str):
                payload = json.loads(payload)
            payload = dict(payload or {})
            payload["loop_label"] = "窗台薄荷"
            conn.execute(
                text("UPDATE app.quests SET payload = CAST(:payload AS jsonb) WHERE id = :id"),
                {"payload": json.dumps(payload, ensure_ascii=False), "id": quest_id},
            )
        return {
            "trip_id": trip_id,
            "walk_id": walk_id,
            "return_id": return_id,
            "quest_id": quest_id,
            "travel": travel,
            "swap": swap,
        }

    def _window(self, csrf: str, trip_id: str) -> str:
        for day in range(6):
            CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE) + timedelta(days=day)
            self.app.state.runtime.clock = lambda: CLOCK["now"]
            suggested = self.client.post(
                "/api/v1/quests/suggest",
                headers=headers(csrf),
                json={"mode": "game", "trigger": "user_request", "trip_id": trip_id, "context": {"scene": "street", "minutes": 30, "remaining_min": 30}},
            ).json()
            quest_id = suggested.get("quest_id") or ""
            if quest_id and suggested.get("template_id") == "street_window":
                self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=headers(csrf), json={"action": "accept"})
                CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
                self.app.state.runtime.clock = lambda: CLOCK["now"]
                return quest_id
            if quest_id:
                self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=headers(csrf), json={"action": "cancel"})
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
        self.app.state.runtime.clock = lambda: CLOCK["now"]
        raise RuntimeError("window quest missing")


def write_counts(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID) -> dict:
    with runtime.engine.connect() as conn:
        bind_user(conn, owner_id, runtime.environment)
        revision = conn.execute(
            text("SELECT coalesce(max(revision), 0) FROM app.plan_versions WHERE trip_id = :trip"),
            {"trip": trip_id},
        ).scalar_one()
        proposals = conn.execute(
            text("SELECT count(*) FROM app.plan_proposals WHERE trip_id = :trip"),
            {"trip": trip_id},
        ).scalar_one()
        books = conn.execute(
            text("SELECT count(*) FROM app.journals WHERE trip_id = :trip"),
            {"trip": trip_id},
        ).scalar_one()
        grants = conn.execute(
            text(
                """
                SELECT count(*) FROM app.quest_materials m
                JOIN app.quests q ON q.id = m.quest_id
                WHERE q.trip_id = :trip AND m.revoked_at IS NULL AND m.allowed_for_journal
                """
            ),
            {"trip": trip_id},
        ).scalar_one()
        moments = conn.execute(
            text("SELECT count(*) FROM app.journal_moments WHERE trip_id = :trip"),
            {"trip": trip_id},
        ).scalar_one()
    return {
        "plan_revision": int(revision),
        "proposals": int(proposals),
        "books": int(books),
        "grants": int(grants),
        "moments": int(moments),
    }
