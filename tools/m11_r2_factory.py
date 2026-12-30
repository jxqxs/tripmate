"""用登录后的业务接口准备 M11 R2 工厂初态。不直接插入数据库。"""
import json
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.ai.transport import FixtureTransport
from app.main import create_app
from app.services.accounts import provision_user

ROOT = Path(__file__).resolve().parents[1]
ZONE = ZoneInfo("Asia/Shanghai")
CLOCK = {"now": datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)}
NOTE = "武康路有一扇蓝窗，窗台上有一盆薄荷。"
OUT = ROOT / "local" / "artifacts" / "m11-r2"
PIC = Path("/tmp/tm-m11-qa/TripMate-M11-QA/sample-images/picA-camera.png")


def main() -> None:
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "invite"
    app = create_app(env=env, use_dotenv=False, transport=FixtureTransport())
    app.state.runtime.clock = lambda: CLOCK["now"]
    stamp = uuid.uuid4().hex[:6]
    password = f"r2-{stamp}-pass"
    names = {key: f"r2{key.lower()}-{stamp}" for key in ("EMPTY", "SH2", "REC", "INBOOK", "PENDING")}
    try:
        report = {
            "batch": "M11-R2-batch2",
            "environment": "invite",
            "clock": CLOCK["now"].isoformat(),
            "accounts": {},
        }
        for key, name in names.items():
            provision_user(app.state.runtime.engine, name, password)
            report["accounts"][key] = {"username": name}
        client = TestClient(app)
        report["SH2"] = _sh2(client, names["SH2"], password)
        report["REC"] = _street(client, names["REC"], password, join=False)
        report["INBOOK"] = _street(client, names["INBOOK"], password, join=True)
        report["PENDING"] = _pending(client, names["PENDING"], password)
        report["EMPTY"] = _empty(client, names["EMPTY"], password)
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "batch2-factory.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        secret = Path("/tmp/tm-m11-r2")
        secret.mkdir(parents=True, exist_ok=True)
        path = secret / "batch2-accounts.txt"
        path.write_text("\n".join(f"{key} {names[key]} {password}" for key in names) + "\n", encoding="utf-8")
        path.chmod(0o600)
        print(json.dumps({"wrote": str(OUT / "batch2-factory.json"), "users": names}, ensure_ascii=False))
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def _login(client, username, password):
    session = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert session.status_code == 200, session.text
    return session.json()["csrf_token"]


def _headers(csrf, key=None):
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


def _sh2_plan():
    return {
        "city": "上海",
        "party_size": 2,
        "budget_fen": 120000,
        "days": 2,
        "dates": ["2026-10-03", "2026-10-04"],
        "activities": [
            {"id": "river", "name": "苏州河", "place": "苏州河", "day": 1, "start": "10:00", "end": "12:00", "status": "visited", "locked": False, "reservation": False, "cost_slot": None},
            {"id": "book", "name": "旧书店", "place": "旧书店", "day": 2, "start": "13:30", "end": "15:00", "status": "visited", "locked": False, "reservation": False, "cost_slot": None},
            {"id": "bund", "name": "外滩滨江夜景漫步", "place": "外滩", "aliases": ["江边夜景", "江边看夜景"], "day": 2, "start": "18:00", "end": "18:30", "status": "planned", "locked": False, "reservation": False, "cost_slot": None},
            {"id": "return", "name": "锁定返程", "place": "车站", "day": 2, "start": "20:30", "end": "21:00", "status": "confirmed", "locked": True, "reservation": True, "cost_slot": None},
        ],
        "costs": [],
    }


def _book(ids):
    ticket_ids = [item for item in ids[2:] if item]
    return {
        "book_title": "河岸漫游",
        "page_count": 2,
        "pages": [
            {
                "page_id": "p1",
                "title": "河边慢慢走",
                "refs": [ids[0]],
                "compose": {"version": 3, "pageTitle": "河边慢慢走", "pack": "herb", "sections": [{"id": "p1s1", "title": "河边", "content": "桥下的水一晃一晃。", "originalText": "桥下的水一晃一晃。", "layout": "letter", "photoIds": [], "refs": [ids[0]]}]},
            },
            {
                "page_id": "p2",
                "title": "旧书里的站名",
                "refs": [ids[1], *ticket_ids],
                "compose": {
                    "version": 3,
                    "pageTitle": "旧书里的站名",
                    "pack": "post",
                    "sections": [
                        {"id": "p2s1", "title": "梧桐", "content": "武康路上起了风，梧桐的叶影从鞋面上掠过去。", "originalText": "武康路上起了风，梧桐的叶影从鞋面上掠过去。", "layout": "letter", "photoIds": [], "refs": [ids[1]]},
                        {"id": "p2s2", "title": "车票", "content": "在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。", "originalText": "在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。", "layout": "letter", "photoIds": [], "refs": ticket_ids},
                    ],
                },
            },
        ],
    }


def _sh2(client, username, password):
    csrf = _login(client, username, password)
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "上海 · 河岸漫游"})
    trip_id = created.json()["trip_id"]
    planned = client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"plan": _sh2_plan()})
    quotes = ["昨天桥下的水一晃一晃。", "今天武康路上起了风，梧桐的叶影从鞋面上掠过去。", "今天在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。"]
    ids = []
    for index, quote in enumerate(quotes):
        saved = client.post(
            f"/api/v1/trips/{trip_id}/journal/moments",
            headers=_headers(csrf),
            json={"text": quote, "keep_whole": index == 2},
        )
        ids.extend(str(item["id"]) for item in (saved.json().get("items") or []) if item.get("id"))
    book = _book(ids)
    media_id = ""
    if PIC.exists():
        uploaded = client.post("/api/v1/media", headers={"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}, files={"files": ("picA.png", PIC.read_bytes(), "image/png")}, data={"trip_id": trip_id})
        if uploaded.status_code == 200:
            items = uploaded.json().get("items") or []
            media_id = str((items[0] or {}).get("media_id") or (items[0] or {}).get("id") or "")
            if media_id:
                book["pages"][1]["compose"]["sections"][1]["photoIds"] = [media_id]
    journal = client.post("/api/v1/journals", headers=_headers(csrf), json={"trip_id": trip_id, "title": "河岸漫游", "original_note": "\n".join(quotes), "media_ids": [media_id] if media_id else [], "compose": book["pages"][0]["compose"], "book": book})
    latest = client.get(f"/api/v1/trips/{trip_id}/journal")
    plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()
    bund = next(item for item in plan["plan"]["activities"] if item["id"] == "bund")
    locked = next(item for item in plan["plan"]["activities"] if item["id"] == "return")
    body = latest.json()
    return {
        "trip_id": trip_id,
        "journal_id": journal.json().get("journal_id"),
        "pages": body.get("book", {}).get("page_count"),
        "bund": bund["start"],
        "locked": locked["start"],
        "media_id": media_id,
        "readback": latest.status_code,
    }


def _street(client, username, password, join: bool):
    csrf = _login(client, username, password)
    trip = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "上海 · 蓝窗"}).json()["trip_id"]
    client.post(f"/api/v1/trips/{trip}/plan", headers=_headers(csrf), json={"plan": _sh2_plan()})
    seen = []
    last = ""
    for day in range(4):
        CLOCK["now"] = datetime(2026, 10, 1, 16, 0, tzinfo=ZONE) + timedelta(days=day)
        for _slot in range(2):
            if len(seen) >= 5:
                break
            suggested = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={"mode": "game", "trigger": "user_request", "trip_id": trip, "context": {"scene": "street", "minutes": 30, "remaining_min": 30}},
            )
            quest_id = suggested.json().get("quest_id")
            if not quest_id:
                continue
            client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "accept"})
            client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
            seen.append({"quest_id": quest_id, "template_id": suggested.json().get("template_id")})
            last = quest_id
    CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
    material = {}
    if last:
        material = client.post(
            f"/api/v1/quests/{last}/materials",
            headers=_headers(csrf),
            json={"text": NOTE, "join_journal": join, "keep_note": not join, "kind": "note"},
        ).json()
    records = client.get(f"/api/v1/trips/{trip}/records").json()
    row = next((item for item in records.get("items") or [] if item.get("id") == last), {})
    badges = client.get("/api/v1/badges?mode=game").json()
    street = next((item for item in badges.get("catalog") or [] if item.get("rule_id") == "street_observer"), {})
    citation = 1 if row.get("fragment") else 0
    return {
        "trip_id": trip,
        "quest_id": last,
        "completed": len(seen),
        "templates": [item["template_id"] for item in seen],
        "note": row.get("text"),
        "in_journal": row.get("in_journal"),
        "selected": row.get("selected"),
        "fragment": row.get("fragment"),
        "citation": citation,
        "street": street.get("progress"),
        "joined_items": len(material.get("items") or []),
    }


def _pending(client, username, password):
    csrf = _login(client, username, password)
    trip = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "上海 · 待决"}).json()["trip_id"]
    client.post(f"/api/v1/trips/{trip}/plan", headers=_headers(csrf), json={"plan": _sh2_plan()})
    quotes = ["昨天桥下的水一晃一晃。", "今天在旧书店翻到一张旧车票，站名已经看不清了。"]
    ids = []
    for quote in quotes:
        saved = client.post(f"/api/v1/trips/{trip}/journal/moments", headers=_headers(csrf), json={"text": quote})
        ids.append(saved.json()["items"][0]["id"])
    ids.append(ids[-1])
    book = _book([ids[0], ids[0], ids[1]])
    client.post("/api/v1/journals", headers=_headers(csrf), json={"trip_id": trip, "title": "待决", "original_note": "\n".join(quotes), "book": book, "compose": book["pages"][0]["compose"]})
    turned = client.post(
        "/api/v1/turns",
        headers=_headers(csrf),
        json={"text": "外滩挪到晚上七点。还有，手账第二页写短一点，把车票留着。", "persona": "gentle", "trip_id": trip},
    )
    body = turned.json()
    pending = client.get(f"/api/v1/trips/{trip}/pending-cards").json()
    return {
        "trip_id": trip,
        "action": body.get("action"),
        "proposal_id": (body.get("proposal") or {}).get("proposal_id"),
        "patch": bool((body.get("journal") or {}).get("before")),
        "root_run_id": body.get("root_run_id"),
        "restored_proposal": bool((pending or {}).get("proposal")),
        "restored_journal": bool((pending or {}).get("journal")),
    }


def _empty(client, username, password):
    csrf = _login(client, username, password)
    trips = client.get("/api/v1/trips").json()["trips"]
    return {"trips": len(trips), "csrf_ok": bool(csrf)}


if __name__ == "__main__":
    main()
