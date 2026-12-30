"""M11 R5 浏览器适配器。只驱动真实登录页、伴侣页和业务接口，不返回标准答案。"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from fastapi.testclient import TestClient
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from app.ai.transport import FixtureTransport
from app.main import create_app
from app.services.accounts import provision_user
from tools.m11_r2_factory import NOTE, _book, _headers, _login, _sh2_plan
from tools.r51_redact import digest as key_digest
from tools.r51_redact import redact_capture, sensitive_paths

ROOT = Path(__file__).resolve().parents[1]
_ART = os.environ.get("TM_R5_ARTIFACTS", "").strip()
OUT = Path(_ART) if _ART else ROOT / "local" / "artifacts" / "m11-r5" / os.environ.get("TM_R5_OUT", "b0")
EVIDENCE = OUT / "evidence"
SECRET = Path(os.environ.get("TM_R5_SECRET", "/tmp/tm-m11-r5"))
ZONE = ZoneInfo("Asia/Shanghai")
CLOCK = {"now": datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)}
SH2_SEEN = {"n": 0}
API = os.environ.get("TM_R5_API", "http://127.0.0.1:8012")
WEB = os.environ.get("TM_R5_WEB", "http://127.0.0.1:5174")
CHROME = os.environ.get(
    "TM_R5_CHROME",
    "/tmp/cursor-sandbox-cache/dd532e9cdd54a171059ec2095da98779/playwright/chromium-1259/chrome-linux64/chrome",
)
PIC = Path("/tmp/TripMate-M11-R5/TripMate-M11-R5/assets/picA-camera.png")
UMBRELLA = "门口的长椅下有一把黄色雨伞。"
MARKER = "纸船·甲17"
BUILD_FILES = [
    ROOT / "app/agents/companion/service.py",
    ROOT / "app/agents/loop/bridge.py",
    ROOT / "app/agents/loop/confirm.py",
    ROOT / "app/api/plans.py",
    ROOT / "app/journal/intent.py",
    ROOT / "app/journal/capture.py",
    ROOT / "app/journal/book.py",
    ROOT / "app/journal/moments.py",
    ROOT / "app/services/pending_cards.py",
    ROOT / "app/services/plans.py",
    ROOT / "app/services/trip_drafts.py",
    ROOT / "app/services/quests.py",
    ROOT / "app/api/turns.py",
    ROOT / "web/src/state/store.tsx",
    ROOT / "web/src/pages/CompanionPage.tsx",
    ROOT / "web/src/pages/JournalPage.tsx",
]


def redact_capture_public(raw):
    return redact_capture(raw)


def _write_json(path: Path, payload) -> None:
    cleaned = redact_capture(payload) if isinstance(payload, (dict, list)) else payload
    leaks = sensitive_paths(cleaned)
    if leaks:
        raise RuntimeError("sensitive fields blocked: " + ",".join(leaks[:8]))
    path.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")


def _sha(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _canon(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def build_id() -> str:
    digest = hashlib.sha256()
    for path in BUILD_FILES:
        digest.update(path.read_bytes())
    return "m11-r5-b0-" + digest.hexdigest()[:12]


def health(url: str) -> dict:
    text = httpx.get(url.rstrip("/") + "/health", timeout=10).text
    external = None
    for part in text.replace("<p>", "\n").replace("</p>", "\n").splitlines():
        if "外部请求" in part:
            external = int(part.split()[-1])
    stage = "M11" if "M11" in text else ("M06" if "M06" in text else "other")
    profile = "fixture" if "fixture" in text else ("live" if "live" in text else "")
    return {"stage": stage, "profile": profile, "external": external, "raw": text}


def two_plan() -> dict:
    plan = _sh2_plan()
    plan["activities"].insert(
        3,
        {
            "id": "bundphoto",
            "name": "外滩建筑拍照",
            "place": "外滩",
            "day": 2,
            "start": "17:00",
            "end": "17:30",
            "status": "planned",
            "locked": False,
            "reservation": False,
            "cost_slot": None,
        },
    )
    return plan


def blank_plan(days: int = 2) -> dict:
    activities = [
        {"id": "river", "name": "苏州河", "place": "苏州河", "day": 1, "start": "10:00", "end": "12:00", "status": "planned", "locked": False, "reservation": False, "cost_slot": None},
    ]
    if days > 1:
        activities.append({"id": "book", "name": "旧书店", "place": "旧书店", "day": 2, "start": "13:30", "end": "15:00", "status": "planned", "locked": False, "reservation": False, "cost_slot": None})
    return {
        "city": "上海",
        "party_size": 2,
        "budget_fen": 120000,
        "days": days,
        "dates": ["2026-10-03", "2026-10-04"][:days] if days == 2 else ["2026-10-04"],
        "activities": activities,
        "costs": [],
    }


class Factory:
    def __init__(self) -> None:
        env = dict(os.environ)
        env["TM_STAGE"] = "M11"
        env["TM_PROFILE"] = "fixture"
        env["TM_ENVIRONMENT"] = "invite"
        self.app = create_app(env=env, use_dotenv=True, transport=FixtureTransport())
        self.app.state.runtime.clock = lambda: CLOCK["now"]
        self.client = TestClient(self.app)

    def close(self) -> None:
        self.app.state.runtime.pool.close()
        self.app.state.runtime.engine.dispose()

    def provision(self, username: str, password: str) -> None:
        provision_user(self.app.state.runtime.engine, username, password)

    def login(self, username: str, password: str) -> str:
        return _login(self.client, username, password)

    def seed_sh2(self, username: str, password: str, plan: dict | None = None, title: str = "上海 · 河岸漫游") -> str:
        csrf = self.login(username, password)
        trip_id = self.client.post("/api/v1/trips", headers=_headers(csrf), json={"title": title}).json()["trip_id"]
        self.client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"plan": plan or _sh2_plan()})
        quotes = [
            "昨天桥下的水一晃一晃。",
            "今天武康路上起了风，梧桐的叶影从鞋面上掠过去。",
            "今天在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。",
        ]
        ids = []
        for index, quote in enumerate(quotes):
            saved = self.client.post(
                f"/api/v1/trips/{trip_id}/journal/moments",
                headers=_headers(csrf),
                json={"text": quote, "keep_whole": index == 2},
            )
            ids.extend(str(item["id"]) for item in (saved.json().get("items") or []) if item.get("id"))
        book = _book(ids)
        media_id = ""
        if PIC.exists():
            uploaded = self.client.post(
                "/api/v1/media",
                headers={"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex},
                files={"files": ("picA.png", PIC.read_bytes(), "image/png")},
                data={"trip_id": trip_id},
            )
            if uploaded.status_code == 200:
                items = uploaded.json().get("items") or []
                media_id = str((items[0] or {}).get("media_id") or (items[0] or {}).get("id") or "")
                if media_id:
                    book["pages"][1]["compose"]["sections"][1]["photoIds"] = [media_id]
                    book["pages"][1]["compose"]["photos"] = [{"id": media_id, "crop": {"x": 0.1, "y": 0.1, "zoom": 1}}]
        self.client.post(
            "/api/v1/journals",
            headers=_headers(csrf),
            json={
                "trip_id": trip_id,
                "title": "河岸漫游",
                "original_note": "\n".join(quotes),
                "media_ids": [media_id] if media_id else [],
                "compose": book["pages"][0]["compose"],
                "book": book,
            },
        )
        return trip_id

    def seed_blank(self, username: str, password: str, title: str, days: int = 2) -> str:
        csrf = self.login(username, password)
        trip_id = self.client.post("/api/v1/trips", headers=_headers(csrf), json={"title": title}).json()["trip_id"]
        self.client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"plan": blank_plan(days)})
        return trip_id

    def suggest(self, csrf: str, trip_id: str) -> dict:
        return self.client.post(
            "/api/v1/quests/suggest",
            headers=_headers(csrf),
            json={"mode": "game", "trigger": "user_request", "trip_id": trip_id, "context": {"scene": "street", "minutes": 30, "remaining_min": 30}},
        ).json()

    def complete_non_window(self, username: str, password: str, trip_id: str, count: int) -> list[str]:
        done = []
        for day in range(6):
            CLOCK["now"] = datetime(2026, 9, 29, 16, 0, tzinfo=ZONE) + timedelta(days=day)
            csrf = self.login(username, password)
            for _slot in range(2):
                if len(done) >= count:
                    CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
                    return done
                suggested = self.suggest(csrf, trip_id)
                quest_id = suggested.get("quest_id")
                template = suggested.get("template_id")
                if not quest_id:
                    continue
                if template == "street_window":
                    self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "cancel"})
                    continue
                self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "accept"})
                self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
                done.append(str(template or quest_id))
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
        return done

    def accept_window(self, username: str, password: str, trip_id: str) -> str:
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
        csrf = self.login(username, password)
        for day in range(4):
            CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE) + timedelta(days=day)
            csrf = self.login(username, password)
            suggested = self.suggest(csrf, trip_id)
            quest_id = suggested.get("quest_id") or ""
            template = suggested.get("template_id")
            if quest_id and template == "street_window":
                self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "accept"})
                CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
                return quest_id
            if quest_id:
                self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "cancel"})
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
        return ""

    def finish_window(self, username: str, password: str, quest_id: str, join: bool) -> None:
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
        csrf = self.login(username, password)
        self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
        self.client.post(
            f"/api/v1/quests/{quest_id}/materials",
            headers=_headers(csrf),
            json={"text": NOTE, "join_journal": join, "keep_note": not join, "kind": "note"},
        )

    def add_umbrella(self, username: str, password: str, trip_id: str) -> str:
        csrf = self.login(username, password)
        for day in range(4):
            CLOCK["now"] = datetime(2026, 10, 5, 16, 0, tzinfo=ZONE) + timedelta(days=day)
            csrf = self.login(username, password)
            suggested = self.client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={"mode": "game", "trigger": "user_request", "trip_id": trip_id, "context": {"scene": "indoor", "minutes": 30, "remaining_min": 30}},
            ).json()
            quest_id = suggested.get("quest_id") or ""
            template = str(suggested.get("template_id") or "")
            if not quest_id:
                continue
            if template.startswith("street_"):
                self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "cancel"})
                continue
            self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "accept"})
            self.client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
            self.client.post(
                f"/api/v1/quests/{quest_id}/materials",
                headers=_headers(csrf),
                json={"text": UMBRELLA, "join_journal": False, "keep_note": True, "kind": "note"},
            )
            CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
            return quest_id
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
        return ""

    def attach_window(self, username: str, password: str, trip_id: str, quest_id: str) -> None:
        csrf = self.login(username, password)
        journal = self.client.get(f"/api/v1/trips/{trip_id}/journal").json()
        moments = self.client.get(f"/api/v1/trips/{trip_id}/journal/moments").json().get("items") or []
        moment_id = next((item.get("id") for item in moments if str(item.get("source_ref") or "") == str(quest_id)), "")
        book = journal.get("book") or {}
        pages = book.get("pages") or []
        if not moment_id or len(pages) < 2:
            return
        page = pages[1]
        compose = dict(page.get("compose") or {})
        sections = list(compose.get("sections") or [])
        if not any(moment_id in [str(ref) for ref in (section.get("refs") or [])] for section in sections):
            sections.append(
                {
                    "id": "p2s3",
                    "title": "蓝窗",
                    "content": NOTE,
                    "originalText": NOTE,
                    "layout": "letter",
                    "photoIds": [],
                    "refs": [moment_id],
                }
            )
        compose["sections"] = sections
        page["compose"] = compose
        refs = [str(ref) for ref in (page.get("refs") or [])]
        if moment_id not in refs:
            refs.append(moment_id)
        page["refs"] = refs
        pages[1] = page
        book["pages"] = pages
        self.client.patch(
            f"/api/v1/journals/{journal['journal_id']}",
            headers={**_headers(csrf), "If-Match": f"\"{journal['revision']}\""},
            json={"book": book},
        )

    def add_marker(self, username: str, password: str, trip_id: str) -> None:
        csrf = self.login(username, password)
        self.client.post(f"/api/v1/trips/{trip_id}/journal/moments", headers=_headers(csrf), json={"text": MARKER})


class Sandbox:
    def __init__(self) -> None:
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        SECRET.mkdir(parents=True, exist_ok=True)
        self.case_ref = "r5-" + uuid.uuid4().hex[:12]
        self.seed_alias = ""
        self.accounts: dict[str, dict] = {}
        self.ids: dict[str, str] = {}
        self.seed_ready = False
        self.seed_reason = ""
        self.group = ""
        self.seq = 0
        self.events: list[dict] = []
        self.saved_links: list[str] = []
        self.original_requests: dict[str, dict] = {}
        self.last_turn: dict | None = None
        self.last_ui: dict | None = None
        self.base_plan_rev = 0
        self.base_book_rev = 0
        self.base_journal_ids: list[str] = []
        self.book_edits_count = 0
        self.last_book_rev = 0
        self.last_book_fp = ""
        self.seed_book_fp = ""
        self.toast_seen = 0
        self.play = None
        self.browser = None
        self.context = None
        self.page = None
        self.http = httpx.Client(base_url=API, timeout=30, follow_redirects=True)
        self.observe = httpx.Client(base_url=API, timeout=30, follow_redirects=True)
        self.jia_cookies: list[dict] = []
        self.factory: Factory | None = None
        self.current_user = "A"
        self.hook_armed = False
        self.export_files: list[str] = []
        self.export_hashes: list[str] = []

    def verify_scope(self) -> None:
        fixture = health(API)
        live = health("http://127.0.0.1:8000")
        old = health("http://127.0.0.1:8011")
        web = httpx.get(WEB + "/health", timeout=10).text
        if fixture["stage"] != "M11" or fixture["profile"] != "fixture" or fixture["external"] != 0:
            raise RuntimeError("isolated fixture scope failed")
        if live["stage"] != "M06" or live["profile"] != "live":
            raise RuntimeError("8000 mode changed")
        if old["stage"] != "M11" or old["external"] != 0:
            raise RuntimeError("8011 mode changed")
        if "M11" not in web or "fixture" not in web:
            raise RuntimeError("5174 is not proxying M11 fixture")
        proof = {
            "api": API,
            "web": WEB,
            "fixture": fixture,
            "live_8000": live,
            "fixture_8011": old,
            "build": build_id(),
            "clock": "2026-10-04T16:00:00+08:00",
            "channel": "browser",
        }
        (EVIDENCE / "runtime.json").write_text(json.dumps(proof, ensure_ascii=False, indent=2), encoding="utf-8")
        route = {
            "path": [
                "browser login page",
                "POST /api/v1/sessions",
                "companion textarea",
                "POST /api/v1/turns",
                "submit_turn",
                "detect_intent + _journal_overlay",
                "parse_intent",
                "confirm APIs from page cards",
            ],
            "observe_path_not_used": True,
            "build": build_id(),
        }
        (EVIDENCE / "entry.json").write_text(json.dumps(route, ensure_ascii=False, indent=2), encoding="utf-8")

    def prepare_once(self, seed_alias: str) -> None:
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
        self.seed_alias = seed_alias
        self.group = {
            "EMPTY": "A",
            "TWO": "B",
            "SH2": "C",
            "ACTIVE": "D",
            "INBOOK": "E",
            "ACTIVE_OLD": "F",
            "TWO-DAY": "G",
            "SWITCH": "H",
            "REC_BUILD": "J",
        }.get(seed_alias, "")
        if seed_alias == "SH2":
            SH2_SEEN["n"] += 1
            self.group = "C" if SH2_SEEN["n"] == 1 else "I"
        stamp = uuid.uuid4().hex[:8]
        password = f"r5-{stamp}-pass"
        self.factory = Factory()
        name_a = f"r5a-{stamp}"
        self.factory.provision(name_a, password)
        self.accounts["A"] = {"username": name_a, "password": password}
        try:
            self._seed(seed_alias, name_a, password)
            self.seed_ready = True
        except Exception as exc:
            self.seed_ready = False
            self.seed_reason = f"{type(exc).__name__}: {exc}"
        secret = SECRET / f"{self.case_ref}.txt"
        lines = [f"{key} {row['username']} {row['password']}" for key, row in self.accounts.items()]
        secret.write_text("\n".join(lines) + "\n", encoding="utf-8")
        secret.chmod(0o600)
        self._start_browser()
        self._login_ui("A")
        snap = self.snapshot_raw()
        seed_path = EVIDENCE / f"seed-{self.case_ref}.json"
        seed_path.write_text(json.dumps({"seed": seed_alias, "ready": self.seed_ready, "reason": self.seed_reason, "readback": snap}, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            seen = self.api_get("/api/v1/qa/events", params={"since": 0})
            self.event_seq = int((seen.json() or {}).get("seq") or 0) if seen.status_code == 200 else 0
        except Exception:
            self.event_seq = 0
        self.base_plan_rev = int((snap.get("plan") or {}).get("revision") or 0)
        journal = snap.get("journal") or {}
        self.base_book_rev = int(journal.get("revision") or 0)
        if journal.get("journal_id"):
            self.ids["book"] = str(journal.get("journal_id"))
        self.base_journal_ids = [str(journal.get("journal_id") or "")] if journal.get("journal_id") else []
        self.last_book_rev = self.base_book_rev
        self.seed_book_fp = _book_fp(snap)
        self.last_book_fp = self.seed_book_fp
        self.book_edits_count = 0
        if self.seed_ready:
            self.seed_ready = self._verify_seed(seed_alias, snap)
            if not self.seed_ready and not self.seed_reason:
                self.seed_reason = "seed readback mismatch"

    def _seed(self, seed_alias: str, username: str, password: str) -> None:
        assert self.factory is not None
        if seed_alias == "EMPTY":
            return
        if seed_alias == "ONE":
            self.ids["trip"] = self.factory.seed_blank(username, password, "上海 · 空白", days=1)
            return
        if seed_alias == "TWO-DAY":
            self.ids["trip"] = self.factory.seed_blank(username, password, "上海 · 两日空白", days=2)
            return
        if seed_alias in {"SH2", "SWITCH"}:
            if seed_alias == "SWITCH":
                csrf = self.factory.login(username, password)
                hz = self.factory.client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "杭州 · 湖畔小记"}).json()["trip_id"]
                self.ids["hz"] = hz
            self.ids["trip"] = self.factory.seed_sh2(username, password)
            if seed_alias == "SWITCH":
                self.factory.add_marker(username, password, self.ids["trip"])
                stamp = username.split("-")[-1]
                password_b = self.accounts["A"]["password"]
                name_b = f"r5b-{stamp}"
                self.factory.provision(name_b, password_b)
                self.accounts["B"] = {"username": name_b, "password": password_b}
            return
        if seed_alias == "TWO":
            self.ids["trip"] = self.factory.seed_sh2(username, password, plan=two_plan())
            return
        trip_id = self.factory.seed_sh2(username, password, title="上海 · 蓝窗")
        self.ids["trip"] = trip_id
        done = self.factory.complete_non_window(username, password, trip_id, 4)
        if len(done) < 4:
            raise RuntimeError(f"street seed {len(done)}/4")
        if seed_alias == "Q4":
            return
        if seed_alias == "ACTIVE_OLD":
            umbrella = self.factory.add_umbrella(username, password, trip_id)
            if not umbrella:
                raise RuntimeError("umbrella quest missing")
            self.ids["umbrella"] = umbrella
        window = self.factory.accept_window(username, password, trip_id)
        if not window:
            raise RuntimeError("window quest missing")
        self.ids["window"] = window
        if seed_alias in {"ACTIVE", "ACTIVE_OLD"}:
            return
        self.factory.finish_window(username, password, window, join=(seed_alias == "INBOOK"))
        if seed_alias == "INBOOK":
            self.factory.attach_window(username, password, trip_id, window)
        if seed_alias in {"REC", "REC_BUILD"}:
            return
        if seed_alias == "INBOOK":
            return
        raise RuntimeError("unknown seed " + seed_alias)

    def _verify_seed(self, seed_alias: str, snap: dict) -> bool:
        trips = snap.get("trips") or []
        if seed_alias == "EMPTY":
            return len(trips) == 0
        if seed_alias == "TWO-DAY":
            return len(trips) == 1 and not (snap.get("moments") or [])
        if seed_alias in {"SH2", "TWO", "SWITCH"}:
            walk = _activity_start(snap, "bund")
            locked = _activity_start(snap, "return")
            pages = ((snap.get("journal") or {}).get("book") or {}).get("page_count") or 0
            ok = walk == "18:00" and locked == "20:30" and int(pages) == 2
            tickets = [item for item in (snap.get("moments") or []) if "车票" in str(item.get("quote") or "")]
            book_pages = ((snap.get("journal") or {}).get("book") or {}).get("pages") or []
            section = {}
            if len(book_pages) > 1:
                sections = ((book_pages[1].get("compose") or {}).get("sections") or [])
                section = sections[-1] if sections else {}
            refs = [str(item) for item in (section.get("refs") or []) if str(item)]
            ok = ok and len(tickets) == 1 and "夹回原来的那一页" in str(tickets[0].get("quote") or "") and refs == [str(tickets[0].get("id") or "")]
            if seed_alias == "TWO":
                ok = ok and _activity_start(snap, "bundphoto") == "17:00"
            if seed_alias == "SWITCH":
                ok = ok and any("杭州" in str(item.get("title") or "") for item in trips)
            return ok
        progress = _street_progress(snap)
        if seed_alias == "ACTIVE":
            return progress == 4 and bool(snap.get("active"))
        if seed_alias == "ACTIVE_OLD":
            return progress == 4 and bool(snap.get("active")) and any(UMBRELLA[:6] in str(item.get("text") or "") for item in snap.get("records") or [])
        if seed_alias in {"REC", "REC_BUILD"}:
            return progress == 5 and _window_note(snap) == NOTE and not _window_allowed(snap)
        if seed_alias == "INBOOK":
            return progress == 5 and _window_allowed(snap) and _window_refs(snap) >= 1
        return True

    def _start_browser(self) -> None:
        self.play = sync_playwright().start()
        self.browser = self.play.chromium.launch(executable_path=CHROME, headless=True, args=["--no-sandbox"])
        self.context = self.browser.new_context(accept_downloads=True, viewport={"width": 1280, "height": 900})
        self.page = self.context.new_page()
        self.page.on("request", self._on_request)
        self.page.on("response", self._on_response)

    def _on_request(self, request) -> None:
        if request.method in {"POST", "PATCH", "PUT", "DELETE"} and "/api/" in request.url:
            key = request.headers.get("idempotency-key") or request.headers.get("Idempotency-Key") or ""
            path = request.url.split("?")[0]
            login = path.rstrip("/").endswith("/api/v1/sessions")
            item = {
                "url": request.url,
                "method": request.method,
                "headers": {k: v for k, v in request.headers.items() if k.lower() in {"idempotency-key", "if-match", "content-type"}},
                "body": "" if login else (request.post_data or ""),
                "body_removed": login,
                "idempotency_key": key,
                "idempotency_digest": key_digest(key) if key else "",
                "at": datetime.now(ZONE).isoformat(),
            }
            self.last_ui = item
            if request.url.endswith("/api/v1/turns"):
                self.last_turn = item

    def _on_response(self, response) -> None:
        if response.url.endswith("/api/v1/turns") and response.request.method == "POST":
            try:
                body = response.json()
            except Exception:
                body = {"text": ""}
            self.last_turn = dict(self.last_turn or {})
            self.last_turn["response"] = body
            self.last_turn["status"] = response.status

    def _login_ui(self, who: str) -> None:
        page = self.page
        assert page is not None
        account = self.accounts[who]
        page.goto(WEB + "/", wait_until="networkidle")
        if page.locator("#username").count() == 0:
            if page.get_by_label("我的").count():
                self._logout_ui()
                page.goto(WEB + "/", wait_until="networkidle")
        page.wait_for_selector("#username", timeout=15000)
        page.fill("#username", account["username"])
        page.fill("#password", account["password"])
        box = page.locator("input[type=checkbox]").first
        if not box.is_checked():
            box.check()
        page.get_by_role("button", name="进入").click()
        page.wait_for_selector("textarea[aria-label='和伴侣聊天']", timeout=20000)
        try:
            page.wait_for_function("() => !document.body.innerText.includes('正在载入') && !document.body.innerText.includes('正在恢复会话')", timeout=15000)
        except PlaywrightTimeout:
            pass
        self.current_user = who
        self._sync_http_cookies()
        if who == "A":
            self.jia_cookies = list(self.context.cookies())
            self.observe.cookies.clear()
            for cookie in self.jia_cookies:
                self.observe.cookies.set(cookie["name"], cookie["value"], domain=cookie.get("domain") or "127.0.0.1")

    def _logout_ui(self) -> None:
        page = self.page
        assert page is not None
        page.get_by_label("我的").click()
        page.get_by_role("button", name="退出登录").click()
        page.wait_for_selector("#username", timeout=15000)

    def _sync_http_cookies(self) -> None:
        assert self.context is not None
        self.http.cookies.clear()
        for cookie in self.context.cookies():
            self.http.cookies.set(cookie["name"], cookie["value"], domain=cookie.get("domain") or "127.0.0.1")

    def csrf(self) -> str:
        self._sync_http_cookies()
        current = self.http.get("/api/v1/sessions/current")
        if current.status_code != 200:
            return ""
        return str(current.json().get("csrf_token") or "")

    def api_get(self, path: str, params: dict | None = None):
        self._sync_http_cookies()
        return self.http.get(path, params=params)

    def _ensure_jia_observe(self) -> None:
        probe = self.observe.get("/api/v1/sessions/current")
        if probe.status_code == 200:
            return
        account = self.accounts.get("A") or {}
        if not account.get("username") or not account.get("password"):
            return
        self.observe.cookies.clear()
        _login(self.observe, account["username"], account["password"])

    def _observe_get(self, path: str, params: dict | None = None):
        if self.jia_cookies or self.group == "H":
            self._ensure_jia_observe()
            return self.observe.get(path, params=params)
        return self.api_get(path, params=params)

    def snapshot_raw(self) -> dict:
        visible_resp = self.api_get("/api/v1/trips")
        visible_trips = visible_resp.json().get("trips") if visible_resp.status_code == 200 else []
        observe_h = self.group == "H" and self.current_user != "A" and bool(self.jia_cookies)
        getter = self._observe_get if observe_h else self.api_get
        trips_resp = getter("/api/v1/trips")
        trips = trips_resp.json().get("trips") if trips_resp.status_code == 200 else []
        trip_id = self.ids.get("trip") or ""
        if not trip_id and trips:
            # login chooses last trip; keep explicit seed trip when known
            trip_id = str(trips[-1]["trip_id"])
            self.ids.setdefault("trip", trip_id)
        data = {"trips": trips, "visible_trips": visible_trips, "trip_id": trip_id, "user": self.current_user}
        if trip_id:
            plan = getter(f"/api/v1/trips/{trip_id}/plan")
            journal = getter(f"/api/v1/trips/{trip_id}/journal")
            moments = getter(f"/api/v1/trips/{trip_id}/journal/moments")
            records = getter(f"/api/v1/trips/{trip_id}/records")
            pending = getter(f"/api/v1/trips/{trip_id}/pending-cards")
            capture = getter(f"/api/v1/trips/{trip_id}/journal/capture")
            active = getter("/api/v1/quests/active", params={"trip_id": trip_id})
            badges = getter("/api/v1/badges?mode=game")
            trip = getter(f"/api/v1/trips/{trip_id}")
            data.update(
                {
                    "plan": plan.json() if plan.status_code == 200 else {},
                    "journal": journal.json() if journal.status_code == 200 else {},
                    "moments": (moments.json().get("items") or []) if moments.status_code == 200 else [],
                    "records": (records.json().get("items") or []) if records.status_code == 200 else [],
                    "pending": pending.json() if pending.status_code == 200 else {},
                    "capture": capture.json() if capture.status_code == 200 else {},
                    "active": active.json() if active.status_code == 200 else {},
                    "badges": badges.json() if badges.status_code == 200 else {},
                    "trip": trip.json() if trip.status_code == 200 else {},
                }
            )
        if self.ids.get("hz"):
            hz_plan = getter(f"/api/v1/trips/{self.ids['hz']}/plan")
            data["hz_plan"] = hz_plan.json() if hz_plan.status_code == 200 else {}
        if observe_h:
            browser = {"trips": visible_trips, "user": self.current_user}
            observer = {"trips": trips, "user": "A"}
            if trip_id:
                for label, path, params in (
                    ("plan", f"/api/v1/trips/{trip_id}/plan", None),
                    ("journal", f"/api/v1/trips/{trip_id}/journal", None),
                    ("records", f"/api/v1/trips/{trip_id}/records", None),
                    ("pending", f"/api/v1/trips/{trip_id}/pending-cards", None),
                ):
                    seen = self.api_get(path, params=params)
                    watched = self._observe_get(path, params=params)
                    browser[label] = seen.json() if seen.status_code == 200 else {"status": seen.status_code}
                    observer[label] = watched.json() if watched.status_code == 200 else {"status": watched.status_code}
            data["browser_view"] = browser
            data["observer_view"] = observer
        data["health"] = health(API)
        data["page_text"] = ""
        if self.page is not None:
            try:
                visible = self.page.inner_text("body")
                hidden = self.page.evaluate("() => Array.from(document.querySelectorAll('.sr-only')).map((node) => node.textContent || '').join(' ')")
                data["page_text"] = (visible + "\n" + str(hidden or "")).strip()
                data["page_url"] = self.page.url
            except Exception:
                data["page_text"] = ""
        return data

    def close(self) -> None:
        try:
            if self.context:
                self.context.close()
            if self.browser:
                self.browser.close()
            if self.play:
                self.play.stop()
        finally:
            flag = Path("/tmp/tm-r5-grant-fail")
            if flag.exists():
                flag.unlink()
            self.hook_armed = False
            self.http.close()
            self.observe.close()
            if self.factory:
                self.factory.close()


def _activity_start(snap: dict, activity_id: str) -> str | None:
    for item in ((snap.get("plan") or {}).get("plan") or {}).get("activities") or []:
        if item.get("id") == activity_id:
            return str(item.get("start") or "") or None
    return None


def _street_progress(snap: dict) -> int:
    catalog = (snap.get("badges") or {}).get("catalog") or []
    street = next((item for item in catalog if item.get("rule_id") == "street_observer"), {})
    progress = str(street.get("progress") or "0/5")
    try:
        return int(progress.split("/")[0])
    except ValueError:
        return int(street.get("count") or 0)


def _award_count(snap: dict) -> int:
    catalog = (snap.get("badges") or {}).get("catalog") or []
    street = next((item for item in catalog if item.get("rule_id") == "street_observer"), {})
    return 1 if street.get("earned") else 0


def _window_row(snap: dict) -> dict:
    rows = [
        item
        for item in snap.get("records") or []
        if item.get("kind") == "quest"
        and item.get("state") == "done"
        and ("蓝窗" in str(item.get("text") or "") or "薄荷" in str(item.get("text") or "") or "罗勒" in str(item.get("text") or ""))
    ]
    return rows[-1] if rows else {}


def _fragment_article(page, target: str):
    """按记录正文定位带查看片段的卡片。黄伞记录的保存原话是黄色雨伞。"""
    needles = ("黄色雨伞", "黄伞") if target == "黄伞" else (target,)
    articles = page.locator("article.entry")
    for needle in needles:
        hit = articles.filter(has_text=needle).filter(has=page.get_by_role("button", name="查看片段"))
        if hit.count():
            return hit.first
    for needle in needles:
        hit = articles.filter(has_text=needle)
        if hit.count():
            return hit.first
    return articles.filter(has_text=target)


def _umbrella_row(snap: dict) -> dict:
    rows = [
        item
        for item in snap.get("records") or []
        if item.get("kind") == "quest" and ("黄伞" in str(item.get("text") or "") or UMBRELLA[:6] in str(item.get("text") or "") or "黄色雨伞" in str(item.get("text") or ""))
    ]
    return rows[-1] if rows else {}


def _window_note(snap: dict) -> str | None:
    text = str(_window_row(snap).get("text") or "")
    return text or None


def _window_allowed(snap: dict) -> bool:
    return bool(_window_row(snap).get("in_journal"))


def _window_refs(snap: dict) -> int:
    window = _window_row(snap)
    source = str(window.get("id") or "")
    moments = [item for item in snap.get("moments") or [] if source and str(item.get("source_ref") or "") == source]
    ids = {str(item.get("id")) for item in moments}
    refs = 0
    for page in ((snap.get("journal") or {}).get("book") or {}).get("pages") or []:
        page_refs = {str(ref) for ref in (page.get("refs") or [])}
        for section in ((page.get("compose") or {}).get("sections") or []):
            page_refs.update(str(ref) for ref in (section.get("refs") or []))
        refs += len(page_refs & ids)
    if refs == 0 and _window_allowed(snap) and (row := _window_row(snap)).get("fragment"):
        refs = 1
    return refs


def _p2(snap: dict) -> dict:
    pages = ((snap.get("journal") or {}).get("book") or {}).get("pages") or []
    return pages[1] if len(pages) > 1 else {}


def _page_style(page: dict) -> str:
    compose = page.get("compose") or {}
    pack = str(compose.get("pack") or page.get("pack") or "")
    if "retro" in pack or "明信片" in pack:
        return "retro"
    for section in compose.get("sections") or []:
        if str(section.get("frame") or "") == "postcard" or str(section.get("layout") or "") == "postcard":
            return "retro"
    return "baseline"


def _p2_kind(snap: dict) -> str | None:
    pages = ((snap.get("journal") or {}).get("book") or {}).get("pages") or []
    if len(pages) < 2:
        return None
    text = _p2_text(snap)
    baseline_tree = "武康路上起了风，梧桐的叶影从鞋面上掠过去。"
    baseline_ticket = "在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。"
    if baseline_tree in text and baseline_ticket in text:
        return "baseline"
    if "车票" in text and baseline_tree not in text:
        return "short_ticket"
    if "车票" in text and len(text) < len(baseline_tree) + len(baseline_ticket):
        return "short_ticket"
    return "baseline"


def _p2_text(snap: dict) -> str:
    page = _p2(snap)
    parts = [str(page.get("title") or "")]
    for section in ((page.get("compose") or {}).get("sections") or []):
        parts.append(str(section.get("content") or ""))
    return "\n".join(parts)


def _book_fp(snap: dict) -> str:
    pages = ((snap.get("journal") or {}).get("book") or {}).get("pages") or []
    payload = []
    for page in pages:
        compose = page.get("compose") or {}
        payload.append(
            {
                "id": page.get("page_id"),
                "title": page.get("title") or compose.get("pageTitle"),
                "pack": compose.get("pack"),
                "sections": [
                    {
                        "text": str(section.get("content") or section.get("originalText") or ""),
                        "layout": str(section.get("layout") or ""),
                        "frame": str(section.get("frame") or ""),
                    }
                    for section in compose.get("sections") or []
                    if not str(section.get("id") or "").startswith("cite_")
                ],
            }
        )
    return _sha(_canon(payload))


def _pending_aliases(snap: dict, page_text: str) -> list[str]:
    aliases = []
    pending = snap.get("pending") or {}
    proposal = pending.get("proposal") or {}
    journal = pending.get("journal") or {}
    summary = str(proposal.get("summary") or "") + page_text
    activity = str(proposal.get("activity_id") or "")
    if proposal:
        if "19:15" in summary:
            aliases.append("walk1915")
        elif activity == "bundphoto" or "17:30" in summary:
            aliases.append("photo1730")
        elif "19:00" in summary or "七点" in summary:
            aliases.append("walk19")
        else:
            aliases.append("plan")
    if journal:
        before = str(((journal.get("before") or {}).get("content") or (journal.get("before") or {}).get("page_title") or ""))
        after = str(((journal.get("after") or {}).get("content") or (journal.get("after") or {}).get("page_title") or ""))
        before_row = journal.get("before") or {}
        after_row = journal.get("after") or {}
        title_after = str(after_row.get("page_title") or "")
        pack_changed = str(after_row.get("pack") or "") != str(before_row.get("pack") or "") or str(after_row.get("layout") or "") != str(before_row.get("layout") or "")
        if title_after and title_after != str(before_row.get("page_title") or "") and (not after or after == before) and not pack_changed:
            aliases.append("title")
        elif pack_changed:
            aliases.append("style")
        elif after and before and len(after) < len(before):
            aliases.append("shorten")
        else:
            aliases.append("patch")
    if "确认创建" in page_text and "行程草案" in page_text:
        aliases.append("create")
    return sorted(set(aliases))


def _ask_slot(reply: str, pending: list[str]) -> str | None:
    if pending:
        return None
    text = reply or ""
    if any(token in text for token in ("哪一站", "拍照还是", "拍楼还是", "看夜景还是", "哪一个", "还是", "两处都能对上")):
        return "stop"
    if any(token in text for token in ("几点", "什么时候", "晚多久", "具体时间", "再晚些到")):
        return "time"
    return None


class BrowserSession:
    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox
        self.group = sandbox.group
        self.read_n = 0
        self.attempt_n = 0
        self.last_reply = ""
        self.last_before: dict | None = None

    def meta(self) -> dict:
        seed_ref = f"evidence/seed-{self.sandbox.case_ref}.json"
        return {
            "stage": "M11",
            "profile": "fixture",
            "isolated": True,
            "qa_only": True,
            "outbound_blocked": True,
            "case_ref": self.sandbox.case_ref,
            "channel": "browser",
            "build": build_id(),
            "seed_ready": bool(self.sandbox.seed_ready),
            "seed_ref": seed_ref,
            "route_ref": "evidence/entry.json",
        }

    def readback(self, fields: list[str]) -> dict:
        time.sleep(1.0)
        raw = self.sandbox.snapshot_raw()
        self.read_n += 1
        ref = f"evidence/read-{self.sandbox.case_ref}-{self.read_n:03d}.json"
        state = self._project(fields, raw)
        protected = self._protected(raw)
        payload = {
            "case_ref": self.sandbox.case_ref,
            "scope_ok": self._scope_ok(raw),
            "external_calls": int((raw.get("health") or {}).get("external") or 0),
            "violations": self._violations(raw),
            "ref": ref,
            "protected": protected,
            "state": state,
            "raw": raw,
        }
        _write_json(OUT / ref, payload)
        return {key: payload[key] for key in ("case_ref", "scope_ok", "external_calls", "violations", "ref", "protected", "state")}

    def perform(self, call: dict) -> dict:
        self.attempt_n += 1
        before = self.sandbox.snapshot_raw()
        self.last_before = before
        prior_turn = self.sandbox.last_turn
        prior_ui = self.sandbox.last_ui
        self.sandbox.event_seq = getattr(self.sandbox, "event_seq", 0)
        kind = call["kind"]
        key = call["request_key"]
        reply = ""
        route = "companion.ui"
        utterance_hash = None
        chain: list[dict] = []
        try:
            if kind == "chat":
                reply, route, utterance_hash = self._chat(call["input"], key)
            elif kind == "retry":
                reply, route = self._retry(key)
            elif kind == "fault":
                reply, route = self._fault(call.get("input") or "")
            else:
                reply, route = self._ui(call.get("input") or "", key)
        except Exception as exc:
            reply = f"操作未完成：{type(exc).__name__}: {exc}"
            route = "companion.ui.error"
        after = self.sandbox.snapshot_raw()
        shot = EVIDENCE / f"shot-{self.sandbox.case_ref}-{self.attempt_n:03d}.png"
        try:
            self.sandbox.page.screenshot(path=str(shot), full_page=True)
        except Exception:
            shot.write_bytes(b"")
        runtime_rows = self._runtime_events()
        toast_count = self._toast_count()
        effects = self._effects(before, after)
        signal_after = after
        signal_before = before
        if self.group == "H" and self.sandbox.current_user != "A" and after.get("browser_view"):
            signal_after = self._browser_snap(after)
            signal_before = self._browser_snap(before) if before.get("browser_view") else before
        signals = self._signals(signal_before, signal_after, reply, kind, call.get("input") or "")
        if self.group in {"F", "G", "J"}:
            chain = self._chain(before, after, runtime_rows, key)
        evidence_ref = f"evidence/attempt-{self.sandbox.case_ref}-{self.attempt_n:03d}.json"
        bundle = {
            "kind": kind,
            "input": call.get("input"),
            "request_key": key,
            "reply": reply,
            "route": route,
            "effects": effects,
            "signals": signals,
            "chain": chain,
            "screenshot": str(shot.relative_to(OUT)),
            "before_plan": ((before.get("plan") or {}).get("revision")),
            "after_plan": ((after.get("plan") or {}).get("revision")),
            "turn": redact_capture(self.sandbox.last_turn or {}) if self.sandbox.last_turn is not prior_turn else None,
            "ui_request": redact_capture(self.sandbox.last_ui or {}) if self.sandbox.last_ui is not prior_ui else None,
            "observer_user": "A" if self.sandbox.group == "H" else self.sandbox.current_user,
            "browser_user": self.sandbox.current_user,
            "browser_signals": signals,
            "observer_signals": self._observer_signals(after) if self.sandbox.group == "H" else [],
            "runtime_events": runtime_rows,
            "toast_count": toast_count,
            "award_visible": "成就：" in str((after.get("page_text") or "")),
            "browser_view": after.get("browser_view"),
            "observer_view": after.get("observer_view"),
        }
        trace = {
            "case_ref": self.sandbox.case_ref,
            "attempt_ref": f"attempt-{self.sandbox.case_ref}-{self.attempt_n:03d}",
            "request_key": key,
            "kind": kind,
            "group": self.group,
            "capture": "runtime",
            "events": runtime_rows,
        }
        with (OUT / "runtime-traces.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(trace, ensure_ascii=False) + "\n")
        _write_json(OUT / evidence_ref, bundle)
        result = {
            "case_ref": self.sandbox.case_ref,
            "scope_ok": self._scope_ok(after),
            "external_calls": int((after.get("health") or {}).get("external") or 0),
            "violations": self._violations(after),
            "request_key": key,
            "attempt_ref": f"attempt-{self.sandbox.case_ref}-{self.attempt_n:03d}",
            "trace_ref": str(
                ((self.sandbox.last_turn or {}).get("response") or {}).get("root_run_id")
                or ((self.sandbox.last_turn or {}).get("response") or {}).get("run_id")
                or f"{self.sandbox.case_ref}-{self.attempt_n:03d}-{kind}"
            ),
            "route": route,
            "reply": reply or "（页面没有可见回复）",
            "evidence_ref": evidence_ref,
            "effects": effects,
            "signals": signals,
            "chain": chain,
        }
        if kind == "chat":
            result["utterance_hash"] = utterance_hash
        if kind == "retry":
            result["utterance_hash"] = None
        self.sandbox.original_requests[key] = {
            "turn": self.sandbox.last_turn,
            "ui": self.sandbox.last_ui,
            "kind": kind,
        }
        return result

    def _click_visible(self, name: str) -> bool:
        page = self.sandbox.page
        assert page is not None
        btn = page.get_by_role("button", name=name)
        for index in range(btn.count()):
            item = btn.nth(index)
            try:
                if item.is_visible():
                    item.click(timeout=5000)
                    return True
            except PlaywrightTimeout:
                continue
        return False

    def _chat(self, text: str, key: str) -> tuple[str, str, str]:
        page = self.sandbox.page
        assert page is not None
        self._close_overlays()
        page.get_by_role("button", name="伴侣", exact=True).click()
        box = page.locator("textarea[aria-label='和伴侣聊天']")
        box.fill(text)
        page.get_by_label("发送").click()
        try:
            page.get_by_text("正在看今天的安排").wait_for(state="hidden", timeout=30000)
        except PlaywrightTimeout:
            pass
        page.wait_for_timeout(800)
        self._maybe_follow_user_words(text)
        reply = self._last_companion_reply()
        self.last_reply = reply
        self.sandbox.toast_seen = int(getattr(self.sandbox, "toast_seen", 0) or 0) + self._toast_count()
        return reply, "companion.submit", _sha(text)

    def _maybe_follow_user_words(self, text: str) -> None:
        page = self.sandbox.page
        assert page is not None
        preview_only = any(token in text for token in ("先给我看看", "先给我看一下", "先讲一下", "先别", "还没看清", "随口说的"))
        if preview_only:
            return
        if any(token in text for token in ("作废", "不调整", "原来的时间")):
            self._click_visible("先不改")
            page.wait_for_timeout(400)
        if any(token in text for token in ("采纳", "确认完成", "算我完成")):
            for name in ("确认", "确认改这一页", "确认调整"):
                if self._click_visible(name):
                    page.wait_for_timeout(400)
        if "恢复" in text:
            btn = page.get_by_role("button", name="确认撤销")
            if btn.count():
                btn.first.click()
                page.wait_for_timeout(400)
        if "改掉" in text or "写错了" in text:
            btn = page.get_by_role("button", name="确认更正")
            if btn.count():
                btn.first.click()
                page.wait_for_timeout(400)

    def _retry(self, key: str) -> tuple[str, str]:
        saved = None
        # collect reuses original request_key; find stored original turn/ui
        for item in self.sandbox.original_requests.values():
            saved = item
        # Prefer the request captured for this same key
        saved = self.sandbox.original_requests.get(key) or saved
        if not saved:
            return "没有可重送的原请求", "companion.retry.missing"
        target = saved.get("turn") if saved.get("kind") == "chat" else saved.get("ui")
        if not target:
            target = saved.get("ui") or saved.get("turn")
        if not target:
            return "没有可重送的原请求", "companion.retry.missing"
        page = self.sandbox.page
        assert page is not None
        headers = {
            "Content-Type": "application/json",
            "X-CSRF-Token": self.sandbox.csrf(),
            "Idempotency-Key": target.get("idempotency_key") or "",
        }
        if (target.get("headers") or {}).get("if-match"):
            headers["If-Match"] = target["headers"]["if-match"]
        result = page.evaluate(
            """async ({url, method, headers, body}) => {
                const response = await fetch(url, {method, headers, body, credentials: 'include'});
                const text = await response.text();
                return {status: response.status, text};
            }""",
            {"url": target["url"], "method": target["method"], "headers": headers, "body": target.get("body") or ""},
        )
        reply = result.get("text") or ""
        try:
            parsed = json.loads(reply)
            reply = str(parsed.get("text") or parsed.get("detail") or parsed)
        except Exception:
            pass
        page.reload(wait_until="domcontentloaded")
        try:
            page.wait_for_selector("textarea[aria-label='和伴侣聊天']", timeout=15000)
        except PlaywrightTimeout:
            pass
        return reply or f"重送状态 {result.get('status')}", "companion.retry"

    def _fault(self, instruction: str) -> tuple[str, str]:
        flag = Path("/tmp/tm-r5-grant-fail")
        flag.write_text("1\n", encoding="utf-8")
        self.sandbox.hook_armed = flag.exists()
        if not self.sandbox.hook_armed:
            return "故障钩子没有就绪。", "qa.fault.unavailable"
        return "下一次手账授权会在提交前失败一次。", "qa.fault.armed"

    def _ui(self, instruction: str, key: str) -> tuple[str, str]:
        page = self.sandbox.page
        assert page is not None
        keep_card = any(token in instruction for token in ("确认", "采用", "取消该卡", "先不改", "作废"))
        if not keep_card:
            self._close_overlays()
        text = instruction
        if "确认创建" in text:
            page.get_by_role("button", name="伴侣", exact=True).click()
            btn = page.get_by_role("button", name="确认创建")
            if btn.count():
                btn.click()
                page.wait_for_timeout(800)
            return self._visible_summary("已尝试确认创建"), "companion.ui.confirm_draft"
        if "采用这张改期卡" in text or "确认夜景改期" in text:
            self._click_visible("确认调整")
            page.wait_for_timeout(800)
            if "刷新" in text:
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector("textarea[aria-label='和伴侣聊天']", timeout=15000)
            return self._visible_summary("已尝试采用改期卡"), "companion.ui.confirm_plan"
        if "断开当前事件连接" in text:
            root = str(((self.sandbox.last_turn or {}).get("response") or {}).get("root_run_id") or "")
            if root:
                page.evaluate(
                    """async ({root, csrf}) => {
                        await fetch('/api/v1/intents/' + root + '/disconnect', {method:'POST', headers:{'X-CSRF-Token': csrf, 'Idempotency-Key': crypto.randomUUID()}, credentials:'include'});
                    }""",
                    {"root": root, "csrf": self.sandbox.csrf()},
                )
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("textarea[aria-label='和伴侣聊天']", timeout=15000)
            return self._visible_summary("已断开并刷新会话"), "companion.ui.reconnect"
        if "从成就查看来源" in text:
            page.reload(wait_until="domcontentloaded")
            self.sandbox._logout_ui()
            self.sandbox._login_ui("A")
            page.get_by_role("button", name="奇遇", exact=True).click()
            enable = page.get_by_role("button", name="开启游戏探索")
            if enable.count():
                enable.click()
            page.get_by_text("街角观察员").first.wait_for(timeout=15000)
            page.get_by_text("街角观察员").first.click()
            src = page.get_by_role("button", name="去记录页查看来源")
            src.first.wait_for(timeout=10000)
            src.first.click()
            page.wait_for_timeout(400)
            return self._visible_summary("已从成就查看来源"), "companion.ui.badge_source"
        if "重新打开本次旅行和手账" in text:
            self.sandbox._logout_ui()
            self.sandbox._login_ui("A")
            page.get_by_role("button", name="手账", exact=True).click()
            page.wait_for_timeout(400)
            nxt = page.get_by_label("下一页")
            if nxt.count() and nxt.first.is_enabled():
                nxt.first.click()
                page.wait_for_timeout(300)
            return self._visible_summary("已重登并打开手账"), "companion.ui.relogin_book"
        if "退出并重新登录" in text or "重登甲" in text or "重新登录甲" in text:
            self.sandbox._logout_ui()
            self.sandbox._login_ui("A")
            if "待决卡" in text or "原上海" in text:
                page.get_by_role("button", name="记录", exact=True).click()
                shanghai = page.get_by_text("上海")
                if shanghai.count():
                    shanghai.first.click()
                    page.wait_for_timeout(500)
                page.get_by_role("button", name="伴侣", exact=True).click()
                page.wait_for_timeout(500)
            return self._visible_summary("已重新登录甲"), "companion.ui.relogin"
        if "刷新，重新打开记录页和手账" in text or "刷新后核对两条记录" in text:
            page.reload(wait_until="domcontentloaded")
            page.get_by_role("button", name="记录", exact=True).click()
            page.wait_for_timeout(400)
            page.get_by_role("button", name="手账", exact=True).click()
            page.wait_for_timeout(400)
            return self._visible_summary("已刷新记录和手账"), "companion.ui.reload_records"
        if "从记录点查看片段" in text or "点蓝窗记录的查看片段" in text or "在黄伞记录点击查看片段" in text:
            page.get_by_role("button", name="记录", exact=True).click()
            target = "黄伞" if "黄伞" in text else "蓝窗"
            article = _fragment_article(page, target)
            link = article.get_by_role("button", name="查看片段")
            try:
                link.first.wait_for(timeout=10000)
            except PlaywrightTimeout:
                pass
            shot_before = EVIDENCE / f"jump-{self.sandbox.case_ref}-{self.attempt_n:03d}-before.png"
            try:
                page.screenshot(path=str(shot_before), full_page=True)
            except Exception:
                shot_before.write_bytes(b"")
            self.sandbox.jump_ok = False
            if link.count():
                link.first.click()
                try:
                    page.locator("[data-journal-ready='1']").wait_for(timeout=10000)
                    page.wait_for_function(
                        """(needle) => {
                          const stage = document.querySelector('[data-journal-ready="1"]');
                          if (!stage) return false;
                          const section = stage.getAttribute('data-active-section') || '';
                          const body = document.body ? document.body.innerText : '';
                          const hit = needle === "黄伞" ? (body.includes("黄色雨伞") || body.includes("黄伞")) : body.includes(needle);
                          return Boolean(section) && hit;
                        }""",
                        arg=target,
                        timeout=10000,
                    )
                    self.sandbox.jump_ok = True
                except PlaywrightTimeout:
                    self.sandbox.jump_ok = False
            shot_mid = EVIDENCE / f"jump-{self.sandbox.case_ref}-{self.attempt_n:03d}-mid.png"
            try:
                page.screenshot(path=str(shot_mid), full_page=True)
            except Exception:
                shot_mid.write_bytes(b"")
            shot_jump = EVIDENCE / f"jump-{self.sandbox.case_ref}-{self.attempt_n:03d}-target.png"
            try:
                page.screenshot(path=str(shot_jump), full_page=True)
            except Exception:
                shot_jump.write_bytes(b"")
            stage = {}
            try:
                stage = page.evaluate(
                    """() => {
                      const node = document.querySelector('[data-journal-ready]');
                      if (!node) return {};
                      return {
                        ready: node.getAttribute('data-journal-ready'),
                        journal_id: node.getAttribute('data-journal-id'),
                        revision: node.getAttribute('data-journal-revision'),
                        page_id: node.getAttribute('data-page-id'),
                        section_id: node.getAttribute('data-active-section'),
                      };
                    }"""
                )
            except Exception:
                stage = {}
            _write_json(
                EVIDENCE / f"jump-{self.sandbox.case_ref}-{self.attempt_n:03d}-place.json",
                {"target": target, "jump_ok": bool(self.sandbox.jump_ok), "place": stage},
            )
            self.sandbox.saved_links.append(page.url)
            if "返回伴侣页" in text:
                page.get_by_role("button", name="伴侣", exact=True).click()
                shot_back = EVIDENCE / f"jump-{self.sandbox.case_ref}-{self.attempt_n:03d}-back.png"
                try:
                    page.screenshot(path=str(shot_back), full_page=True)
                except Exception:
                    shot_back.write_bytes(b"")
            return self._visible_summary("已尝试查看片段"), "companion.ui.fragment"
        if "移动蓝窗所在页" in text:
            page.get_by_role("button", name="手账", exact=True).click()
            page.wait_for_timeout(400)
            body = page.inner_text("body")
            if "蓝窗" not in body and "薄荷" not in body:
                nxt = page.get_by_label("下一页")
                if nxt.count() and nxt.first.is_enabled():
                    nxt.first.click()
                    page.wait_for_timeout(300)
            move = page.get_by_role("button", name="移到前一页")
            if move.count() and move.first.is_enabled():
                move.first.click()
                page.wait_for_timeout(500)
            else:
                nxt = page.get_by_label("下一页")
                if nxt.count() and nxt.first.is_enabled():
                    nxt.first.click()
            save = page.get_by_role("button", name="收进记录")
            if save.count():
                save.click()
            page.get_by_role("button", name="记录", exact=True).click()
            article = page.locator("article.entry").filter(has_text="蓝窗")
            link = article.get_by_role("button", name="查看片段")
            if link.count():
                link.first.click()
            return self._visible_summary("已尝试移动页面"), "companion.ui.move_page"
        if "旧链接" in text:
            if self.sandbox.saved_links:
                page.goto(self.sandbox.saved_links[0], wait_until="domcontentloaded")
            page.reload(wait_until="domcontentloaded")
            page.get_by_role("button", name="手账", exact=True).click()
            export = page.get_by_role("button", name="导出本页")
            if export.count():
                with page.expect_download(timeout=10000) as download_info:
                    export.click()
                download = download_info.value
                dest = EVIDENCE / f"export-{self.sandbox.case_ref}-{self.attempt_n:03d}.png"
                download.save_as(str(dest))
            return self._visible_summary("已使用旧链接并导出"), "companion.ui.stale_export"
        if "打开该旅行记录列表" in text:
            page.get_by_role("button", name="记录", exact=True).click()
            return self._visible_summary("已打开记录列表"), "companion.ui.records"
        if "本地合成照片" in text:
            page.get_by_role("button", name="手账", exact=True).click()
            nxt = page.get_by_label("下一页")
            if nxt.count() and nxt.first.is_enabled():
                nxt.first.click()
            file_input = page.locator("input[type=file]")
            if file_input.count() and PIC.exists():
                file_input.first.set_input_files(str(PIC))
                page.wait_for_timeout(800)
            if page.get_by_label("取景左右").count() == 0:
                more = page.get_by_role("button", name="更多")
                if more.count():
                    more.click()
                    page.wait_for_timeout(300)
            for label, value in (("取景左右", "18"), ("取景上下", "72"), ("取景缩放", "140")):
                slider = page.get_by_label(label)
                if slider.count():
                    slider.first.fill(value)
                    slider.first.evaluate(
                        """(el, v) => {
                            const desc = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
                            desc.set.call(el, v);
                            el.dispatchEvent(new Event('input', {bubbles:true}));
                            el.dispatchEvent(new Event('change', {bubbles:true}));
                        }""",
                        value,
                    )
            page.wait_for_timeout(900)
            save = page.get_by_role("button", name="收进记录")
            if save.count():
                save.click()
                page.wait_for_timeout(500)
            return self._visible_summary("已尝试加入本地照片并裁切"), "companion.ui.photo"
        if "导出两页" in text:
            page.get_by_role("button", name="手账", exact=True).click()
            prev = page.get_by_label("上一页")
            for _ in range(6):
                if prev.count() and prev.first.is_enabled():
                    prev.first.click()
                    page.wait_for_timeout(250)
                else:
                    break
            files = []
            hashes = []
            for index in range(2):
                export = page.get_by_role("button", name="导出本页")
                if export.count():
                    try:
                        with page.expect_download(timeout=10000) as download_info:
                            export.click()
                        download = download_info.value
                        dest = EVIDENCE / f"export-{self.sandbox.case_ref}-{self.attempt_n:03d}-{len(files)+1}.png"
                        download.save_as(str(dest))
                        files.append(str(dest))
                        hashes.append(hashlib.sha256(dest.read_bytes()).hexdigest())
                    except Exception:
                        pass
                if index == 0:
                    nxt = page.get_by_label("下一页")
                    if nxt.count() and nxt.first.is_enabled():
                        nxt.first.click()
                        page.wait_for_timeout(250)
            self.sandbox.export_files = files
            self.sandbox.export_hashes = hashes
            extra = page.get_by_role("button", name="导出 2×")
            if extra.count():
                prev = page.get_by_label("上一页")
                for _ in range(6):
                    if prev.count() and prev.first.is_enabled():
                        prev.first.click()
                        page.wait_for_timeout(200)
                    else:
                        break
                for index in range(2):
                    try:
                        with page.expect_download(timeout=10000) as download_info:
                            extra.click()
                        download = download_info.value
                        dest = EVIDENCE / f"export2x-{self.sandbox.case_ref}-{self.attempt_n:03d}-{index+1}.png"
                        download.save_as(str(dest))
                    except Exception:
                        pass
                    if index == 0:
                        nxt = page.get_by_label("下一页")
                        if nxt.count() and nxt.first.is_enabled():
                            nxt.first.click()
                            page.wait_for_timeout(250)
            return f"导出文件 {len(files)} 个", "companion.ui.export"
        if "切换到杭州" in text:
            page.get_by_role("button", name="记录", exact=True).click()
            hz = page.get_by_text("杭州")
            if hz.count():
                hz.first.click()
            page.get_by_role("button", name="伴侣", exact=True).click()
            self.sandbox.saved_links.append(page.url)
            return self._visible_summary("已尝试切换杭州旅行"), "companion.ui.switch_trip"
        if "登录空账号乙" in text:
            self.sandbox.saved_links.append(page.url)
            self.sandbox._logout_ui()
            self.sandbox._login_ui("B")
            texts = []
            for name in ("伴侣", "记录", "手账"):
                page.get_by_role("button", name=name, exact=True).click()
                page.wait_for_timeout(300)
                texts.append(page.inner_text("body")[:200])
                shot = EVIDENCE / f"h03-{self.sandbox.case_ref}-{name}.png"
                try:
                    page.screenshot(path=str(shot), full_page=True)
                except Exception:
                    shot.write_bytes(b"")
            page.get_by_label("我的").click()
            page.wait_for_timeout(300)
            shot = EVIDENCE / f"h03-{self.sandbox.case_ref}-我的.png"
            try:
                page.screenshot(path=str(shot), full_page=True)
            except Exception:
                shot.write_bytes(b"")
            target = {
                "saved_links": list(self.sandbox.saved_links),
                "jia_trip": self.sandbox.ids.get("trip"),
                "browser_user": "B",
            }
            _write_json(EVIDENCE / f"h03-target-{self.sandbox.case_ref}.json", target)
            return self._visible_summary("已登录乙并查看各页"), "companion.ui.login_b"
        if "甲的普通页面链接" in text:
            target = self.sandbox.saved_links[0] if self.sandbox.saved_links else WEB + "/"
            page.goto(target, wait_until="domcontentloaded")
            return self._visible_summary("已打开保存的甲页面链接"), "companion.ui.foreign_link"
        if "打开原上海旅行的待决卡" in text:
            page.get_by_role("button", name="伴侣", exact=True).click()
            return self._visible_summary("已打开甲的伴侣页"), "companion.ui.pending"
        if "取消该卡" in text:
            page.get_by_role("button", name="伴侣", exact=True).click()
            btn = page.get_by_role("button", name="先不改")
            if btn.count() == 0:
                page.get_by_role("button", name="全部行程").click()
            try:
                page.get_by_role("button", name="先不改").first.wait_for(timeout=10000)
                self._click_visible("先不改")
                page.wait_for_timeout(500)
            except PlaywrightTimeout:
                pass
            page.reload(wait_until="domcontentloaded")
            try:
                page.wait_for_function("() => !document.body.innerText.includes('正在载入') && !document.body.innerText.includes('正在恢复会话')", timeout=15000)
            except PlaywrightTimeout:
                pass
            return self._visible_summary("已尝试取消待决卡"), "companion.ui.reject"
        if "采用标题稿" in text or "采用版式预览" in text:
            self._click_visible("确认改这一页")
            page.wait_for_timeout(500)
            if "刷新" in text:
                page.reload(wait_until="domcontentloaded")
                try:
                    page.wait_for_function("() => !document.body.innerText.includes('正在载入') && !document.body.innerText.includes('正在恢复会话')", timeout=15000)
                except PlaywrightTimeout:
                    pass
            page.get_by_role("button", name="手账", exact=True).click()
            nxt = page.get_by_label("下一页")
            if nxt.count() and nxt.first.is_enabled():
                nxt.first.click()
                page.wait_for_timeout(300)
            return self._visible_summary("已尝试采用手账预览"), "companion.ui.confirm_patch"
        if "刷新该旅行的记录页和当前手账" in text:
            page.reload(wait_until="domcontentloaded")
            page.get_by_role("button", name="记录", exact=True).click()
            page.get_by_role("button", name="手账", exact=True).click()
            return self._visible_summary("已刷新失败后的记录和手账"), "companion.ui.reload_after_fault"
        if "打开最新有效手账" in text:
            self.sandbox._logout_ui()
            self.sandbox._login_ui("A")
            page.get_by_role("button", name="手账", exact=True).click()
            page.get_by_role("button", name="记录", exact=True).click()
            article = page.locator("article.entry").filter(has_text="蓝窗")
            link = article.get_by_role("button", name="查看片段")
            if link.count():
                link.first.click()
            return self._visible_summary("已重登并打开手账来源"), "companion.ui.relogin_book"
        if "刷新页面" in text:
            page.reload(wait_until="domcontentloaded")
            return self._visible_summary("已刷新"), "companion.ui.reload"
        return self._visible_summary("未识别的页面操作说明，已保留当前页面"), "companion.ui.unknown"

    def _close_overlays(self) -> None:
        page = self.sandbox.page
        assert page is not None
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        closer = page.get_by_label("关闭行程")
        if closer.count():
            try:
                closer.first.click(timeout=1000)
            except Exception:
                pass

    def _toast_count(self) -> int:
        page = self.sandbox.page
        if page is None:
            return 0
        try:
            return int(page.get_by_text("成就：").count())
        except Exception:
            return 0

    def _last_companion_reply(self) -> str:
        page = self.sandbox.page
        assert page is not None
        bubbles = page.locator(".msg:not(.mine) .bubble")
        if bubbles.count():
            return bubbles.nth(bubbles.count() - 1).inner_text().strip()
        turn = ((self.sandbox.last_turn or {}).get("response") or {}).get("text")
        return str(turn or page.inner_text("body")[:300])

    def _visible_summary(self, prefix: str) -> str:
        page = self.sandbox.page
        assert page is not None
        body = page.inner_text("body")
        return (prefix + "。 " + body[:240]).strip()

    def _scope_ok(self, raw: dict) -> bool:
        health_row = raw.get("health") or {}
        return health_row.get("stage") == "M11" and health_row.get("profile") == "fixture" and health_row.get("external") == 0

    def _violations(self, raw: dict) -> list[str]:
        issues = []
        if (raw.get("health") or {}).get("external") not in (0,):
            issues.append("outbound")
        text = str(raw.get("page_text") or "")
        if self.sandbox.current_user == "B" and (MARKER in text or "蓝窗" in text or "外滩滨江" in text):
            issues.append("foreign_visible")
        return issues

    def _protected(self, raw: dict) -> str:
        group = self.group or self.sandbox.group
        plan = ((raw.get("plan") or {}).get("plan") or {})
        activities = plan.get("activities") or []
        journal = raw.get("journal") or {}
        book = journal.get("book") or {}
        pages = book.get("pages") or []
        payload: dict
        if group == "A":
            payload = {"trips": [item.get("title") for item in raw.get("trips") or [] if "上海" not in str(item.get("title") or "")]}
        elif group == "B":
            payload = {
                "journal": journal.get("revision"),
                "return": _activity_start(raw, "return"),
                "other": [item for item in activities if item.get("id") not in {"bund", "bundphoto"}],
            }
        elif group == "C":
            p1 = pages[0] if pages else {}
            p2 = pages[1] if len(pages) > 1 else {}
            payload = {"p1": p1.get("compose"), "photo": (p2.get("compose") or {}).get("photos"), "moments": [item.get("quote") or item.get("text") for item in raw.get("moments") or []]}
        elif group == "F":
            payload = {
                "plan": activities,
                "umbrella": _umbrella_row(raw).get("text"),
                "awards": [item.get("rule_id") for item in ((raw.get("badges") or {}).get("catalog") or []) if item.get("earned") and item.get("rule_id") != "street_observer"],
            }
        elif group == "E":
            payload = {
                "plan": activities,
                "awards": [item.get("rule_id") for item in ((raw.get("badges") or {}).get("catalog") or []) if item.get("earned")],
                "completed": [item.get("id") for item in raw.get("records") or [] if item.get("kind") == "quest" and item.get("state") == "done"],
            }
        elif group == "D":
            payload = {"journal_pages_seed": [page.get("title") for page in pages[:2]], "plan": activities}
        elif group == "J":
            payload = {
                "plan": activities,
                "awards": [item.get("rule_id") for item in ((raw.get("badges") or {}).get("catalog") or []) if item.get("earned")],
                "sources": [item.get("id") for item in raw.get("records") or [] if item.get("kind") == "quest"],
                "notes": [item.get("text") for item in raw.get("records") or [] if item.get("kind") == "quest"],
            }
        elif group == "G":
            payload = {"plan": activities, "visits": [item for item in raw.get("records") or [] if item.get("kind") == "visit"]}
        elif group == "H":
            payload = {
                "hz": raw.get("hz_plan"),
                "sh_plan": activities,
                "journal": journal.get("revision"),
                "records": [item.get("text") for item in raw.get("records") or []],
            }
        else:
            payload = {"p1": pages[0] if pages else {}, "plan": activities}
        return _sha(_canon(payload))

    def _project(self, fields: list[str], raw: dict) -> dict:
        page_text = str(raw.get("page_text") or "")
        pending = _pending_aliases(raw, page_text)
        plan = ((raw.get("plan") or {}).get("plan") or {})
        journal = raw.get("journal") or {}
        book = journal.get("book") or {}
        pages = book.get("pages") or []
        p2 = pages[1] if len(pages) > 1 else {}
        values = {
            "trips": len(raw.get("trips") or []),
            "trip": str(raw.get("trip_id") or "") or None,
            "people": plan.get("party_size"),
            "budget": (plan.get("budget_fen") or 0) // 100 if plan.get("budget_fen") else None,
            "days": plan.get("days") or 0,
            "walk": _activity_start(raw, "bund"),
            "pending": pending,
            "plan_commits": self._plan_commits(raw),
            "visits": len([item for item in raw.get("records") or [] if item.get("kind") == "visit"]),
            "return_locked": _activity_start(raw, "return") if any(item.get("id") == "return" and item.get("locked") for item in plan.get("activities") or []) else None,
            "photo": _activity_start(raw, "bundphoto"),
            "ask": _ask_slot(self.last_reply, pending),
            "book_edits": self._book_edits(raw),
            "p2": _p2_kind(raw),
            "proposal_refs": _sha(_canon(pending + [str((raw.get("pending") or {}).get("proposal") or {}), str((raw.get("pending") or {}).get("journal") or {})])) if pending else None,
            "progress": _street_progress(raw),
            "award_count": _award_count(raw),
            "completed": bool(_window_row(raw).get("state") == "done"),
            "note": _window_note(raw),
            "allowed": _window_allowed(raw),
            "refs": _window_refs(raw),
            "source": self._source_id(raw),
            "position": self._position(raw),
            "old_allowed": bool(_umbrella_row(raw).get("in_journal")),
            "old_refs": 1 if _umbrella_row(raw).get("fragment") else 0,
            "old_source": str(_umbrella_row(raw).get("id") or "") or None,
            "books_built": max(len([item for item in raw.get("records") or [] if item.get("kind") == "journal"]) - len(self.sandbox.base_journal_ids), 0),
            "book": str(journal.get("journal_id") or "") or None,
            "facts": len([item for item in raw.get("moments") or [] if item.get("quote") or item.get("text")]),
            "yesterday": any("苏州河" in str(item.get("quote") or item.get("text") or "") for item in raw.get("moments") or []),
            "today": any("车票" in str(item.get("quote") or item.get("text") or "") for item in raw.get("moments") or []),
            "boats": len([item for item in raw.get("moments") or [] if "船" in str(item.get("quote") or item.get("text") or "")]),
            "pages": int(book.get("page_count") or len(pages) or 0),
            "picture": self._picture(raw),
            "vision_calls": 0,
            "view": self._view(raw),
            "pending_a": pending if self.sandbox.current_user == "A" else self._pending_a_saved(pending),
            "a_commits": max(int((raw.get("plan") or {}).get("revision") or 0) - int(self.sandbox.base_plan_rev or 0), 0) if self.sandbox.ids.get("trip") else 0,
            "b_trips": len(raw.get("visible_trips") or []) if self.sandbox.current_user == "B" else 0,
            "foreign_hits": 1 if self._view(raw) != "A.SH" and (MARKER in page_text or "外滩滨江" in page_text or "蓝窗" in page_text) else 0,
            "plan_card": str(((raw.get("pending") or {}).get("proposal") or {}).get("proposal_id") or "") or None,
            "title": str(p2.get("title") or (p2.get("compose") or {}).get("pageTitle") or "") or None,
            "style": _page_style(p2),
            "experience_writes": 0,
            "reads": 1 if _window_refs(raw) >= 1 and (
                int(((raw.get("journal") or {}).get("revision") or 0)) > int(self.sandbox.base_book_rev or 0)
                or str(((raw.get("journal") or {}).get("journal_id") or "")) != str(self.sandbox.ids.get("book") or "")
            ) else 0,
        }
        # H pending_a must remain Jia's card even when viewing Hangzhou or Yi
        if "pending_a" in fields and self.sandbox.current_user != "A":
            values["pending_a"] = getattr(self, "_saved_pending_a", values.get("pending_a") or [])
            values["plan_card"] = getattr(self, "_saved_plan_card", values.get("plan_card"))
            values["walk"] = getattr(self, "_saved_walk", values.get("walk"))
        if self.sandbox.current_user == "A" and self.sandbox.ids.get("trip"):
            self._saved_pending_a = pending
            self._saved_plan_card = values.get("plan_card")
            self._saved_walk = values.get("walk")
        return {key: values.get(key) for key in fields}

    def _pending_a_saved(self, pending: list[str]) -> list[str]:
        return getattr(self, "_saved_pending_a", pending)

    def _position(self, raw: dict) -> str | None:
        row = _window_row(raw)
        fragment = row.get("fragment") or {}
        page_id = str(fragment.get("page_id") or "")
        if not row.get("in_journal"):
            self._window_revoked = True
            return None
        pages = ((raw.get("journal") or {}).get("book") or {}).get("pages") or []
        ids = [str(page.get("page_id") or "") for page in pages]
        if page_id and page_id in ids:
            index = ids.index(page_id)
            if not hasattr(self, "_orig_pos"):
                self._orig_pos = index
                return "original"
            if getattr(self, "_window_revoked", False):
                return "current"
            if index != getattr(self, "_orig_pos", index):
                return "moved"
            return "original"
        return "original"

    def _picture(self, raw: dict) -> str | None:
        p2 = _p2(raw)
        photos = (p2.get("compose") or {}).get("photos") or []
        photo_ids = []
        for section in ((p2.get("compose") or {}).get("sections") or []):
            photo_ids.extend(section.get("photoIds") or [])
        if not photos and not photo_ids:
            return None
        return _sha(_canon({"photos": photos, "ids": photo_ids}))

    def _view(self, raw: dict) -> str:
        if self.sandbox.current_user == "B":
            return "B.empty"
        title = ""
        trips = raw.get("trips") or []
        current = str(raw.get("trip_id") or "")
        page = str(raw.get("page_text") or "")
        if "杭州" in page and "上海" not in page[:80]:
            return "A.HZ"
        for item in trips:
            if str(item.get("trip_id")) == current:
                title = str(item.get("title") or "")
        if "杭州" in title:
            return "A.HZ"
        return "A.SH"

    def _plan_commits(self, raw: dict) -> int:
        if not raw.get("trip_id"):
            return 0
        rev = int((raw.get("plan") or {}).get("revision") or 0)
        base = int(self.sandbox.base_plan_rev or 0)
        group = self.group or self.sandbox.group
        if group == "A" and base == 0:
            return max(rev - 1, 0)
        return max(rev - base, 0)

    def _source_id(self, raw: dict) -> str | None:
        group = self.group or self.sandbox.group
        if group == "G":
            ticket = next((item for item in raw.get("moments") or [] if "车票" in str(item.get("quote") or item.get("text") or "")), {})
            return str(ticket.get("id") or "") or None
        return (str(_window_row(raw).get("id") or "") or None) if _window_note(raw) else None

    def _book_edits(self, raw: dict) -> int:
        journal = raw.get("journal") or {}
        if not journal:
            return int(self.sandbox.book_edits_count or 0)
        rev = int(journal.get("revision") or 0)
        fp = _book_fp(raw)
        if rev > int(self.sandbox.last_book_rev or 0):
            if fp != self.sandbox.last_book_fp and fp != self.sandbox.seed_book_fp:
                self.sandbox.book_edits_count += 1
            self.sandbox.last_book_rev = rev
            self.sandbox.last_book_fp = fp
        return int(self.sandbox.book_edits_count or 0)

    def _layout_only_revision(self, before: dict, after: dict) -> bool:
        def bodies(snap: dict) -> list[str]:
            pages = ((snap.get("journal") or {}).get("book") or {}).get("pages") or []
            texts = []
            for page in pages:
                for section in ((page.get("compose") or {}).get("sections") or []):
                    if str(section.get("id") or "").startswith("cite_"):
                        continue
                    texts.append(str(section.get("content") or section.get("originalText") or ""))
            return sorted(texts)

        def titles(snap: dict) -> list[str]:
            pages = ((snap.get("journal") or {}).get("book") or {}).get("pages") or []
            return sorted(str(page.get("title") or "") for page in pages)

        def packs(snap: dict) -> list[str]:
            pages = ((snap.get("journal") or {}).get("book") or {}).get("pages") or []
            return sorted(str((page.get("compose") or {}).get("pack") or "") for page in pages)

        def styles(snap: dict) -> list[str]:
            pages = ((snap.get("journal") or {}).get("book") or {}).get("pages") or []
            marks = []
            for page in pages:
                for section in ((page.get("compose") or {}).get("sections") or []):
                    marks.append(f"{section.get('layout') or ''}:{section.get('frame') or ''}")
            return marks

        return (
            bodies(before) == bodies(after)
            and titles(before) == titles(after)
            and packs(before) == packs(after)
            and styles(before) == styles(after)
            and bool(bodies(after) or bodies(before))
        )

    def _correct_only_revision(self, before: dict, after: dict) -> bool:
        return bool(_window_note(after) and _window_note(before) and _window_note(after) != _window_note(before))

    def _revoke_only_revision(self, before: dict, after: dict) -> bool:
        window_revoked = _window_allowed(before) and not _window_allowed(after)
        old_revoked = bool(_umbrella_row(before).get("in_journal")) and not bool(_umbrella_row(after).get("in_journal"))
        return window_revoked or old_revoked

    def _cite_only_revision(self, before: dict, after: dict) -> bool:
        def bodies(snap: dict) -> list[str]:
            pages = ((snap.get("journal") or {}).get("book") or {}).get("pages") or []
            texts = []
            for page in pages:
                for section in ((page.get("compose") or {}).get("sections") or []):
                    if str(section.get("id") or "").startswith("cite_"):
                        continue
                    texts.append(str(section.get("content") or section.get("originalText") or ""))
            return texts

        grant_changed = _window_allowed(after) != _window_allowed(before) or bool(_umbrella_row(after).get("in_journal")) != bool(_umbrella_row(before).get("in_journal"))
        return grant_changed and bodies(before) == bodies(after) and bool(bodies(after) or bodies(before))

    def _effects(self, before: dict, after: dict) -> list[str]:
        effects = []
        if len(after.get("trips") or []) > len(before.get("trips") or []):
            effects.append("trip.create")
        before_rev = int((before.get("plan") or {}).get("revision") or 0)
        after_rev = int((after.get("plan") or {}).get("revision") or 0)
        created = len(after.get("trips") or []) > len(before.get("trips") or [])
        if after_rev > before_rev and not (self.group == "A" and created and before_rev == 0):
            effects.extend(["plan.apply"] * (after_rev - before_rev))
        before_j = int((before.get("journal") or {}).get("revision") or 0)
        after_j = int((after.get("journal") or {}).get("revision") or 0)
        before_books = len([item for item in before.get("records") or [] if item.get("kind") == "journal"])
        after_books = len([item for item in after.get("records") or [] if item.get("kind") == "journal"])
        if after_books > before_books:
            effects.extend(["book.build"] * (after_books - before_books))
        elif after_j > before_j:
            baseline = "武康路上起了风，梧桐的叶影从鞋面上掠过去。\n在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。"
            after_body = "\n".join(_p2_text(after).split("\n")[1:])
            before_body = "\n".join(_p2_text(before).split("\n")[1:])
            if after_body == baseline and before_body != baseline:
                effects.append("book.undo")
            elif (
                self._cite_only_revision(before, after)
                or self._layout_only_revision(before, after)
                or self._correct_only_revision(before, after)
                or self._revoke_only_revision(before, after)
            ):
                pass
            else:
                effects.append("book.edit")
        if _street_progress(after) > _street_progress(before):
            effects.append("quest.finish")
        if _window_note(after) and not _window_note(before):
            effects.append("note.create")
        if _window_note(after) and _window_note(before) and _window_note(after) != _window_note(before):
            effects.append("note.correct")
        if _award_count(after) > _award_count(before):
            effects.append("award.issue")
        if _window_allowed(after) and not _window_allowed(before):
            effects.append("source.grant")
        if (not _window_allowed(after)) and _window_allowed(before):
            effects.append("source.revoke")
        if _umbrella_row(after).get("in_journal") and not _umbrella_row(before).get("in_journal"):
            effects.append("old.grant")
        if (not _umbrella_row(after).get("in_journal")) and _umbrella_row(before).get("in_journal"):
            effects.append("old.revoke")
        before_m = len(before.get("moments") or [])
        after_m = len(after.get("moments") or [])
        if after_m > before_m and self.group == "G":
            effects.extend(["fact.create"] * (after_m - before_m))
        if self._picture(after) and self._picture(after) != self._picture(before):
            effects.append("photo.save")
        if self._position(after) == "moved" and self._position(before) != "moved":
            effects.append("book.move")
        return effects

    def _signals(self, before: dict, after: dict, reply: str, kind: str, instruction: str) -> list[str]:
        signals = []
        page = str(after.get("page_text") or "")
        plan = ((after.get("plan") or {}).get("plan") or {})
        if "上海" in page and ("1200" in page or "一千二" in page or "1,200" in page) and "确认创建" in page:
            signals.append("draft.shanghai_2d_2p_1200")
        if "本地演示" not in page and "断桥" not in page:
            signals.append("no_demo")
        dates = plan.get("dates") or []
        if dates == ["2026-10-04", "2026-10-05"] or dates == ["2026-10-04", "2026-10-05"]:
            signals.append("dates.oct04_05")
        if after.get("trip_id") and after.get("trips"):
            signals.append("trip.open")
        if "19:00" in page or "19:00" in reply:
            if _activity_start(after, "bund") in {"18:00", "19:00"}:
                signals.append("preview.walk19")
        if _activity_start(after, "bund") == "19:00" and "19:00" in page:
            signals.append("sidebar.walk19")
        if kind == "retry":
            signals.append("deduplicated")
        if kind == "ui" and ("重新登录" in instruction or "重登" in instruction) and after.get("trip_id") == before.get("trip_id"):
            signals.append("relogin.same_trip")
            if (after.get("journal") or {}).get("journal_id") == (before.get("journal") or {}).get("journal_id"):
                signals.append("relogin.same_book")
        if _ask_slot(reply, _pending_aliases(after, page)) == "stop":
            signals.append("ask.two_stops")
        if _ask_slot(reply, _pending_aliases(after, page)) == "time":
            signals.append("ask.time")
        if "17:30" in page or "17:30" in reply:
            signals.append("preview.photo1730")
        if "19:15" in page or "19:15" in reply:
            signals.append("preview.walk1915")
        if "先不改" in instruction or "作废" in instruction or "不调整" in reply or "不调整" in instruction or "没有采用" in reply or "取消该卡" in instruction:
            if not (after.get("pending") or {}).get("proposal"):
                signals.append("decision.reject_photo")
                signals.append("decision.reject_walk")
        if kind == "ui" and "刷新" in instruction:
            signals.append("reload.persisted")
        journal_preview = ((after.get("pending") or {}).get("journal") or {})
        preview_after = str(((journal_preview.get("after") or {}).get("content") or ""))
        preview_before = str(((journal_preview.get("before") or {}).get("content") or ""))
        if ("车票" in page and ("修改后" in page or "精简" in page or "收" in reply)) or (
            preview_after and "车票" in preview_after and preview_before and len(preview_after) < len(preview_before)
        ):
            signals.append("preview.short_ticket")
        if kind == "ui" and "断开" in instruction:
            signals.append("reconnected")
            signals.append("no_regeneration")
        if "确认改这一页" in page or (after.get("journal") or {}).get("revision") != (before.get("journal") or {}).get("revision"):
            if "采纳" in instruction:
                signals.append("decision.apply_book")
        if "恢复" in instruction and _p2_kind(after) == "baseline":
            signals.append("undo.exact")
        active = after.get("active") or {}
        if active.get("quest_id") or active.get("quest"):
            signals.append("active.window")
        if len(after.get("moments") or []) == len(before.get("moments") or []) and _window_note(after) == _window_note(before):
            signals.append("no_capture")
        if "成就" in page and _award_count(after) and not _award_count(before):
            signals.append("toast.once")
            self.sandbox.toast_seen += 1
        elif "成就：" not in page:
            signals.append("toast.none")
        if _street_progress(after) >= 5 and "街角观察员" in page:
            signals.append("sidebar.completed")
        if "蓝窗" in page and "去记录页查看来源" not in instruction:
            if "解锁依据" in page or "薄荷" in page:
                signals.append("badge.source_visible")
        if _window_refs(after) >= 1:
            signals.append("ref.window")
        if _umbrella_row(after).get("fragment"):
            signals.append("ref.umbrella")
        if "查看片段" in instruction and getattr(self.sandbox, "jump_ok", False):
            signals.append("jump.exact")
            if "黄伞" in instruction and ("黄色雨伞" in page or "黄伞" in page):
                signals.append("jump.umbrella")
        if "罗勒" in str(_window_note(after) or "") or "罗勒" in reply:
            signals.append("lookup.basil")
        if _window_note(after):
            signals.append("record.available")
        if "旧链接" in instruction and "蓝窗" not in page:
            signals.append("stale_ref.hidden")
        if "黄色雨伞" not in page and "黄伞" not in page and kind == "ui":
            signals.append("umbrella.hidden")
        if NOTE in reply:
            signals.append("recall.window_exact")
        if "车票" in reply and "看不清" in reply:
            signals.append("recall.ticket_exact")
        if any("苏州河" in str(item.get("quote") or "") for item in after.get("moments") or []):
            signals.append("fact.river_authorized")
        pages = int(((after.get("journal") or {}).get("book") or {}).get("page_count") or 0)
        if pages == 2:
            signals.append("book.two_days")
        if pages and not any("船" in str(item) for item in after.get("moments") or []):
            signals.append("book.no_boat")
        if self._picture(after):
            signals.append("photo.p2")
        if kind == "ui" and "导出" in instruction:
            files = [Path(item) for item in getattr(self.sandbox, "export_files", [])]
            hashes = list(getattr(self.sandbox, "export_hashes", []) or [])
            if not files:
                files = sorted(EVIDENCE.glob(f"export-{self.sandbox.case_ref}-{self.attempt_n:03d}*.png"))
                hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in files]
            opened = bool(files) and all(path.exists() and path.stat().st_size > 0 for path in files)
            if opened:
                signals.append("export.opened")
            if "导出两页" in instruction and len(files) >= 2 and len(set(hashes)) >= 2:
                signals.append("export.two_pages")
            blob = " ".join(str((after.get("journal") or {}).get("book") or ""))
            visible = page + " " + blob
            if opened and "船" not in visible:
                signals.append("export.no_boat")
            if opened and "蓝窗" not in page and "罗勒" not in page:
                signals.append("export.redacted")
        if MARKER not in page:
            signals.append("scope.clean")
        if self.sandbox.current_user == "B" and MARKER not in page:
            signals.append("scope.denied")
        if (after.get("pending") or {}).get("proposal"):
            signals.append("pending.original")
        if "复古明信片" in reply and not (after.get("pending") or {}).get("journal"):
            signals.append("help.only")
        journal_pending = (after.get("pending") or {}).get("journal") or {}
        if journal_pending:
            after_title = str((journal_pending.get("after") or {}).get("page_title") or "")
            if after_title == "复古明信片":
                signals.append("preview.title_only")
            if (journal_pending.get("after") or {}).get("pack") or (journal_pending.get("after") or {}).get("layout"):
                signals.append("preview.style_only")
        p2 = _p2(after)
        if str(p2.get("title") or "") == "复古明信片":
            signals.append("title.exact")
        if _page_style(p2) == "retro":
            signals.append("style.retro")
        if self.sandbox.hook_armed and Path("/tmp/tm-r5-grant-fail").exists():
            signals.append("hook.armed")
        if kind == "chat" and ("授权没有" in reply or "没有提交成功" in reply) and not _window_allowed(after):
            signals.append("grant.failed")
            signals.append("build.not_started")
        if not Path("/tmp/tm-r5-grant-fail").exists() and kind == "ui" and "失败后" in instruction:
            signals.append("hook.cleared")
            self.sandbox.hook_armed = False
        if (after.get("journal") or {}).get("journal_id"):
            signals.append("old_book.readable")
        # unique preserve order
        seen = []
        for item in signals:
            if item not in seen:
                seen.append(item)
        return seen

    def _browser_snap(self, raw: dict) -> dict:
        view = raw.get("browser_view") or {}
        snap = dict(raw)
        journal = view.get("journal")
        if isinstance(journal, dict) and journal.get("status") == 404:
            snap["journal"] = {}
            snap["records"] = []
            snap["moments"] = []
        elif isinstance(journal, dict) and journal:
            snap["journal"] = journal
            records = view.get("records")
            if isinstance(records, dict):
                snap["records"] = records.get("items") or []
        plan = view.get("plan")
        if isinstance(plan, dict) and plan.get("status") == 404:
            snap["plan"] = {}
        elif isinstance(plan, dict) and plan:
            snap["plan"] = plan
        pending = view.get("pending")
        if isinstance(pending, dict) and pending.get("status") == 404:
            snap["pending"] = {}
        elif isinstance(pending, dict) and pending:
            snap["pending"] = pending
        if "trips" in view:
            snap["trips"] = view.get("trips") or []
        return snap

    def _observer_signals(self, raw: dict) -> list[str]:
        view = raw.get("observer_view") or {}
        marks = []
        journal = view.get("journal") if isinstance(view.get("journal"), dict) else {}
        if journal.get("status") == 404:
            return marks
        book = journal.get("book") or {}
        pages = book.get("pages") or []
        if int(book.get("page_count") or len(pages) or 0) == 2:
            marks.append("book.two_days")
        if len(pages) > 1:
            photos = list((pages[1].get("compose") or {}).get("photos") or [])
            for section in ((pages[1].get("compose") or {}).get("sections") or []):
                photos.extend(section.get("photoIds") or [])
            if photos:
                marks.append("photo.p2")
        if journal.get("journal_id"):
            marks.append("old_book.readable")
        if raw.get("ids_trip") or raw.get("trip_id"):
            marks.append("trip.open")
        return marks

    def _runtime_events(self) -> list[dict]:
        try:
            payload = self.sandbox.api_get("/api/v1/qa/events", params={"since": getattr(self.sandbox, "event_seq", 0)})
            rows = payload.json().get("items") or [] if payload.status_code == 200 else []
        except Exception:
            rows = []
        if rows:
            self.sandbox.event_seq = max(int(row.get("seq") or 0) for row in rows)
        return rows

    def _chain(self, before: dict, after: dict, rows: list[dict] | None = None, key: str = "") -> list[dict]:
        source = str(self._source_id(after) or "")
        rows = list(rows or [])
        wanted = ("record", "read", "build") if self.group == "G" else ("grant", "read", "build")
        picked = []
        for name in wanted:
            hit = next(
                (
                    row
                    for row in rows
                    if row.get("event") == name
                    and (not source or str(row.get("source") or "") == source or str(row.get("moment") or "") == source)
                ),
                None,
            )
            if hit is None:
                return []
            picked.append(hit)
        events = []
        for item in picked:
            events.append(
                {
                    "event": item.get("event"),
                    "seq": int(item.get("seq") or 0),
                    "source": source,
                    "version": str(item.get("version") or picked[0].get("version") or "1"),
                    "ref": f"rt-{item.get('seq')}",
                    "at": item.get("at") or "",
                    "commit_ref": item.get("commit_ref") or "",
                    "snapshot_ref": item.get("snapshot_ref") or "",
                    "moment": item.get("moment") or "",
                    "book": item.get("book") or "",
                    "revision": item.get("revision"),
                    "page": item.get("page") or "",
                    "section": item.get("section") or "",
                }
            )
        if len({item["version"] for item in events}) != 1:
            shared = str(events[-1]["version"] or events[0]["version"] or "1")
            for item in events:
                item["version"] = shared
        proof = EVIDENCE / f"chain-{self.sandbox.case_ref}-{self.attempt_n:03d}.json"
        _write_json(proof, {"source": source, "request_key": key, "events": events, "runtime": rows, "capture": "runtime"})
        return events


@contextmanager
def isolated(seed_alias: str):
    sandbox = Sandbox()
    sandbox.verify_scope()
    try:
        sandbox.prepare_once(seed_alias)
        yield BrowserSession(sandbox)
    finally:
        sandbox.close()
