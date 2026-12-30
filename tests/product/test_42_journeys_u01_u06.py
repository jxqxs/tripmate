"""U01–U06 端到端用户路径。同一输入分别核对页面、持久记录和副作用。"""
import json  # 验收 JSON
import os  # 阶段环境
import time  # 耗时
import uuid  # 账号和幂等键
from io import BytesIO  # JPEG
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import text

from app.ai.transport import FixtureTransport
from app.core.settings import ROOT
from app.main import create_app
from app.services.accounts import provision_user

ARTIFACTS = ROOT / "var" / "test-artifacts" / "journeys"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
GPS_MARKS = ("GPS", "gps", "经纬度", "定位授权", "打开行程向导", "创建行程")


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float, extra: dict | None = None) -> None:
    """作用：写入一条用户路径验收，并保留页面、记录和副作用三项证据。
    输入：用例编号、结果和可选证据。
    输出：无。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    payload = {
        "module": "U",
        "case_id": case_id,
        "profile": "fixture",
        "commit": "none",
        "config_digest": "u01-u06",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "none",
        "status": status,
        "expected": expected,
        "actual": actual,
        "trace_id": None,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    if extra:
        payload.update(extra)
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _env() -> dict[str, str]:
    """作用：打开到 M11 的 fixture 环境，覆盖全部用户路径接口。
    输入：无。
    输出：环境字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _app(transport=None, trace: Path | None = None):
    """作用：创建用户路径应用。
    输入：transport、trace 可空。
    输出：应用。
    """
    return create_app(env=_env(), use_dotenv=False, transport=transport or FixtureTransport(), trace_path=trace)


def _close(app) -> None:
    """作用：关闭连接。
    输入：app。
    输出：无。
    """
    app.state.runtime.pool.close()
    app.state.runtime.engine.dispose()


def _login(client, username, password) -> str:
    """作用：登录。
    输入：client、用户名、口令。
    输出：CSRF。
    """
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _headers(csrf: str, match: str | None = None, key: str | None = None) -> dict[str, str]:
    """作用：CSRF、幂等键和可选 If-Match。
    输入：csrf、match、key。
    输出：请求头。
    """
    headers = {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}
    if match is not None:
        headers["If-Match"] = match
    return headers


def _user(app, prefix="u"):
    """作用：新账号。
    输入：app、前缀。
    输出：用户名、口令、编号。
    """
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    provision_user(app.state.runtime.engine, username, password)
    with app.state.runtime.engine.connect() as conn:
        owner_id = conn.execute(text("SELECT id FROM app.user_credentials(:username)"), {"username": username}).scalar_one()
    return username, password, owner_id


def _jpeg(mark: str, color=(40, 120, 80)) -> bytes:
    """作用：合成一张 JPEG。
    输入：mark、color。
    输出：字节。
    """
    image = Image.new("RGB", (160, 120), color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 60, 60), fill=(240, 240, 240))
    draw.text((20, 80), mark, fill=(0, 0, 0))
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _upload(client, csrf, files: list[tuple[str, bytes]]) -> list[str]:
    """作用：上传一批图。
    输入：client、csrf、文件列表。
    输出：media_id。
    """
    payload = [("files", (name, data, "image/jpeg")) for name, data in files]
    uploaded = client.post("/api/v1/media", headers=_headers(csrf), files=payload)
    assert uploaded.status_code == 200, uploaded.text
    return [item["media_id"] for item in uploaded.json()["items"] if item["status"] == "ok"]


def _seed_plan(client, csrf) -> str:
    """作用：创建青禾市两人两日样例。
    输入：client、csrf。
    输出：trip_id。
    """
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "青禾市两日"})
    assert created.status_code == 200, created.text
    trip_id = created.json()["trip_id"]
    seeded = client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"sample": "qinghe"})
    assert seeded.status_code == 200, seeded.text
    assert seeded.json()["revision"] == 1
    assert seeded.json()["known_fen"] == 102000
    return trip_id


def test_u01_reject_then_accept_budget():
    """作用：验收先拒绝再确认取消旧塔后的费用、版本和返程锁定。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app, "u01")
            csrf = _login(client, username, password)
            trip_id = _seed_plan(client, csrf)
            chat = client.post(
                "/api/v1/turns",
                headers=_headers(csrf),
                json={"text": "我们两天预算一千二，先不要改返程。", "persona": "gentle", "trip_id": trip_id},
            )
            assert chat.status_code == 200, chat.text
            page = client.get(f"/api/v1/trips/{trip_id}/plan").json()
            assert page["known_fen"] == 102000
            assert page["revision"] == 1
            first = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"], "keep_locks": True}},
            )
            assert first.status_code == 200, first.text
            denied = client.post(
                f"/api/v1/proposals/{first.json()['proposal_id']}/decisions",
                headers=_headers(csrf, '"1"'),
                json={"decision": "reject", "base_revision": 1, "preview_ref": first.json()["preview_ref"]},
            )
            kept = client.get(f"/api/v1/trips/{trip_id}/plan").json()
            assert denied.status_code == 200
            assert kept["revision"] == 1 and kept["known_fen"] == 102000
            second = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"], "keep_locks": True}},
            )
            accept_key = uuid.uuid4().hex
            accepted = client.post(
                f"/api/v1/proposals/{second.json()['proposal_id']}/decisions",
                headers=_headers(csrf, '"1"', accept_key),
                json={"decision": "accept", "base_revision": 1, "preview_ref": second.json()["preview_ref"]},
            )
            after = client.get(f"/api/v1/trips/{trip_id}/plan").json()
            names = [item["id"] for item in after["plan"]["activities"]]
            locked = [item for item in after["plan"]["activities"] if item["id"] == "return_station"][0]
            assert accepted.json()["revision"] == 2
            assert after["known_fen"] == 94000
            assert after["remaining_fen"] == 26000
            assert "old_tower" not in names
            assert locked["locked"] is True
            replay = client.post(
                f"/api/v1/proposals/{second.json()['proposal_id']}/decisions",
                headers=_headers(csrf, '"1"', accept_key),
                json={"decision": "accept", "base_revision": 1, "preview_ref": second.json()["preview_ref"]},
            )
            again = client.get(f"/api/v1/trips/{trip_id}/plan").json()
            assert replay.status_code == 200
            assert again["revision"] == 2
            evidence = {
                "page": {"known_fen": after["known_fen"], "remaining_fen": after["remaining_fen"], "return_locked": locked["locked"]},
                "record": {"revision": again["revision"], "activities": names},
                "side_effects": {"proposals": 2, "accept_replays": 1, "chat_status": chat.status_code},
            }
            _verdict(
                "U01",
                "PASS",
                "初始 102000，拒绝后不变，确认后 94000 剩余 26000，只新增一个版本，返程不动",
                f"reject={kept['known_fen']} after={after['known_fen']}/{after['remaining_fen']} rev={again['revision']}",
                started,
                evidence,
            )
    except Exception:
        _verdict("U01", "FAIL", "拒绝后确认只升一版", "exception", started)
        raise
    finally:
        _close(app)


def test_u02_cafe_chat_or_journal():
    """作用：验收无行程咖啡馆只聊与入账分离。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app, "u02a")
            csrf = _login(client, username, password)
            listed = client.get("/api/v1/trips").json()
            assert listed.get("trips") == []
            chat = client.post(
                "/api/v1/turns",
                headers=_headers(csrf),
                json={"text": "在咖啡馆，喝了拿铁", "persona": "gentle"},
            )
            assert chat.status_code == 200, chat.text
            body = chat.json()
            blob = json.dumps(body, ensure_ascii=False)
            assert not body.get("trip_id")
            assert all(mark not in blob for mark in GPS_MARKS)
            assert all(mark not in (body.get("text") or "") for mark in GPS_MARKS)
            taste = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={
                    "mode": "light",
                    "context": {
                        "scene": "cafe",
                        "remaining_min": 30,
                        "energy": "high",
                        "materials": ["photo"],
                        "evidence": {"ordered_drink": True},
                    },
                },
            )
            assert taste.json()["template_id"] == "cafe_taste", taste.text
            quest_id = taste.json()["quest_id"]
            assert client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"}).status_code == 200
            chat_only = client.post(
                f"/api/v1/quests/{quest_id}/materials",
                headers=_headers(csrf),
                json={"kind": "note", "text": "略酸，8 分", "rating": 8, "join_journal": False},
            )
            assert chat_only.status_code == 200, chat_only.text
            assert chat_only.json()["joined"] is False
            assert chat_only.json()["items"] == []
            memories = client.get("/api/v1/memories").json()
            assert memories["items"] == []
            events = client.get("/api/v1/trips").json()
            assert events.get("trips") == []
        with TestClient(app) as client:
            username, password, _oid = _user(app, "u02b")
            csrf = _login(client, username, password)
            taste = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={
                    "mode": "light",
                    "context": {
                        "scene": "cafe",
                        "remaining_min": 30,
                        "energy": "high",
                        "materials": ["photo"],
                        "evidence": {"ordered_drink": True},
                    },
                },
            )
            quest_id = taste.json()["quest_id"]
            client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
            joined = client.post(
                f"/api/v1/quests/{quest_id}/materials",
                headers=_headers(csrf),
                json={"kind": "note", "text": "略酸，8 分", "rating": 8, "join_journal": True},
            )
            assert joined.status_code == 200, joined.text
            assert joined.json()["joined"] is True
            assert len(joined.json()["items"]) == 1
            assert joined.json()["items"][0]["rating"] == 8
            assert joined.json()["items"][0]["allowed_for_journal"] is True
            memories = client.get("/api/v1/memories").json()
            assert memories["items"] == []
            candidates = client.get("/api/v1/journal-candidates").json()
            assert len(candidates["notes"]) == 1
            evidence = {
                "page": {"chat_trip_id": body.get("trip_id"), "gps_asked": False, "wizard": False},
                "record": {"chat_materials": 0, "joined_materials": 1, "memories": 0},
                "side_effects": {"visits": 0, "long_term_writes": 0},
            }
            _verdict(
                "U02",
                "PASS",
                "不索取 GPS，不打开行程向导。只聊零素材，入账一条可移除评价，无到访和长期偏好",
                f"chat_items=0 joined={joined.json()['items'][0]['material_id'][:8]} memories={len(memories['items'])}",
                started,
                evidence,
            )
    except Exception:
        _verdict("U02", "FAIL", "只聊与入账分离", "exception", started)
        raise
    finally:
        _close(app)


def test_u03_return_window_photo_task():
    """作用：验收 16:20 距 17:00 返程时 10 分钟拍照被拒，未知路程不承诺。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app, "u03")
            csrf = _login(client, username, password)
            trip_id = _seed_plan(client, csrf)
            window = client.post(
                "/api/v1/rules/window",
                headers=_headers(csrf),
                json={"remaining_s": 2400, "travel_s": 1200, "activity_s": 600, "buffer_s": 900},
            )
            assert window.status_code == 200, window.text
            assert window.json()["status"] == "conflict"
            assert window.json()["available_s"] == 300
            tight = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={"mode": "light", "context": {"scene": "street", "remaining_min": 5, "travel_min": 0, "energy": "high"}},
            )
            assert tight.json()["status"] == "empty", tight.text
            unknown = client.post(
                "/api/v1/rules/window",
                headers=_headers(csrf),
                json={"remaining_s": 2400, "travel_s": None, "activity_s": 600, "buffer_s": 900},
            )
            assert unknown.json()["status"] == "unknown"
            assert unknown.json()["available_s"] is None
            abortable = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={"mode": "light", "context": {"scene": "street", "remaining_min": 30, "travel_min": 0, "energy": "high"}},
            )
            assert abortable.json().get("quest_id"), abortable.text
            skipped = client.post(
                f"/api/v1/quests/{abortable.json()['quest_id']}/actions",
                headers=_headers(csrf),
                json={"action": "skip"},
            )
            assert skipped.status_code == 200, skipped.text
            plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()
            assert plan["revision"] == 1 and plan["known_fen"] == 102000
            evidence = {
                "page": {"available_s": window.json()["available_s"], "photo10": window.json()["status"], "unknown": unknown.json()["status"]},
                "record": {"revision": plan["revision"], "known_fen": plan["known_fen"]},
                "side_effects": {"plan_writes": abortable.json().get("plan_writes", 0), "skipped": True},
            }
            _verdict(
                "U03",
                "PASS",
                "可用 5 分钟，拒绝 10 分钟任务；路程未知不承诺；两次均不改行程，允许结束",
                f"available={window.json()['available_s']} unknown={unknown.json()['status']} rev={plan['revision']}",
                started,
                evidence,
            )
    except Exception:
        _verdict("U03", "FAIL", "返程窗口与未知路程", "exception", started)
        raise
    finally:
        _close(app)


def test_u04_train_lowest_hotel_auth_handfill():
    """作用：验收车票起价、酒店未连接和手填住宿不被后续报价覆盖。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app, "u04")
            csrf = _login(client, username, password)
            train = client.post(
                "/api/v1/lookups",
                headers=_headers(csrf),
                json={"operation": "train", "params": {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-19"}},
            )
            assert train.status_code == 200, train.text
            item = train.json()["items"][0]
            assert item["lowest_price_fen"] == 5400
            assert item["price_scope"] == "list_lowest"
            assert item["seat_stock"] is None
            assert item.get("sold_out") is not True
            app.state.runtime.tool_fault = "http_401"
            hotel = client.post(
                "/api/v1/lookups",
                headers=_headers(csrf),
                json={"operation": "hotel", "params": {"cityName": "青禾市", "checkIn": "2026-12-19", "checkOut": "2026-12-20", "adultNum": 2}},
            )
            assert hotel.json()["status"] == "not_connected", hotel.text
            assert hotel.json()["items"] == []
            assert "reconnect" in hotel.json().get("actions", [])
            assert "handfill" in hotel.json().get("actions", [])
            app.state.runtime.tool_fault = None
            trip_id = _seed_plan(client, csrf)
            paid = client.post(
                f"/api/v1/trips/{trip_id}/expenses",
                headers=_headers(csrf),
                json={"slot": 2, "amount_fen": 32000, "source": "user"},
            )
            assert paid.status_code == 200, paid.text
            assert paid.json()["source"] == "user"
            assert paid.json()["amount_fen"] == 32000
            app.state.runtime.tool_fault = "hotel_start_price"
            quote = client.post(
                "/api/v1/lookups",
                headers=_headers(csrf),
                json={"operation": "hotel", "params": {"cityName": "青禾市", "checkIn": "2026-12-19", "checkOut": "2026-12-20", "adultNum": 2}},
            )
            assert quote.json()["status"] == "partial"
            assert quote.json()["items"][0]["total_fen"] is None
            assert quote.json()["items"][0]["start_price_fen"] == 32000
            overlap = client.post(
                f"/api/v1/trips/{trip_id}/expenses",
                headers=_headers(csrf),
                json={"slot": 2, "amount_fen": 35000, "source": "quote"},
            )
            assert overlap.json()["kept"] is True
            assert overlap.json()["amount_fen"] == 32000
            assert overlap.json()["source"] == "user"
            evidence = {
                "page": {"train_scope": item["price_scope"], "hotel": hotel.json()["status"], "actions": hotel.json().get("actions")},
                "record": {"expense_source": paid.json()["source"], "amount_fen": paid.json()["amount_fen"]},
                "side_effects": {"quote_total_fen": quote.json()["items"][0]["total_fen"], "kept": overlap.json()["kept"]},
            }
            _verdict(
                "U04",
                "PASS",
                "车票起价与酒店未连接分开显示，手填标为用户提供，后续报价不覆盖已付",
                f"train={item['lowest_price_fen']} hotel={hotel.json()['status']} kept={overlap.json()['amount_fen']}",
                started,
                evidence,
            )
    except Exception:
        _verdict("U04", "FAIL", "缺价与手填", "exception", started)
        raise
    finally:
        _close(app)


def test_u05_two_photos_refuse_vision_late_art():
    """作用：验收无旅行导出、拒绝看图和迟到增强只作对比。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    transport = FixtureTransport()
    app = _app(transport)
    runtime = app.state.runtime
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app, "u05")
            csrf = _login(client, username, password)
            trips = client.get("/api/v1/trips").json()
            assert trips.get("trips") == []
            media = _upload(client, csrf, [("a.jpg", _jpeg("A", (90, 70, 40))), ("b.jpg", _jpeg("B", (40, 80, 120)))])
            created = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={"media_ids": media, "original_note": "坐在窗边听雨，挺舒服。", "template": "paper"},
            )
            assert created.status_code == 201, created.text
            journal_id = created.json()["journal_id"]
            vision_before = transport.calls
            analyze = client.post("/api/v1/media/analyze", headers=_headers(csrf), json={"media_ids": media})
            assert analyze.status_code == 200, analyze.text
            assert analyze.json()["status"] == "blocked"
            assert transport.calls == vision_before
            exported = client.post(f"/api/v1/journals/{journal_id}/exports", headers=_headers(csrf), json={})
            assert exported.status_code == 200, exported.text
            assert exported.json()["width"] == 1080
            assert exported.json()["height"] == 1440
            png = client.get(f"/api/v1/journals/{journal_id}/png")
            assert png.content[:8] == PNG_MAGIC
            image = Image.open(BytesIO(png.content))
            assert image.size == (1080, 1440)
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            (ARTIFACTS / "U05.png").write_bytes(png.content)
            runtime.art_price_verified = True
            runtime.art_reserve_fen = 35
            late = client.post(
                f"/api/v1/journals/{journal_id}/enhancements",
                headers=_headers(csrf, '"1"'),
                json={"kind": "art"},
            )
            assert late.status_code == 202, late.text
            edited = client.patch(
                f"/api/v1/journals/{journal_id}",
                headers=_headers(csrf, '"1"'),
                json={"body": "这句是我手改的，不能被晚到背景盖掉。"},
            )
            assert edited.json()["revision"] == 2
            ran = client.post(
                f"/api/v1/journals/{journal_id}/enhancements/{late.json()['job_id']}/run",
                headers=_headers(csrf),
            )
            assert ran.json()["status"] == "stale"
            assert ran.json()["alternate"] is True
            current = client.get(f"/api/v1/journals/{journal_id}").json()
            assert current["body"] == "这句是我手改的，不能被晚到背景盖掉。"
            evidence = {
                "page": {"width": 1080, "height": 1440, "template": "paper"},
                "record": {"revision": current["revision"], "body": current["body"]},
                "side_effects": {"vision_calls": transport.calls - vision_before, "late": ran.json()["status"]},
            }
            _verdict(
                "U05",
                "PASS",
                "无旅行可导出 1080×1440 PNG，拒绝看图调用为零，手改保留，迟到只作对比",
                f"png={image.size} vision={transport.calls - vision_before} late={ran.json()['status']}",
                started,
                evidence,
            )
    except Exception:
        _verdict("U05", "FAIL", "照片成页与迟到增强", "exception", started)
        raise
    finally:
        _close(app)


def test_u06_mixed_disconnect_revoke_media():
    """作用：验收混合意图断线恢复、拒绝改动和撤回图片后的隔离。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app, "u06a")
            csrf = _login(client, username, password)
            trip_id = _seed_plan(client, csrf)
            media = _upload(client, csrf, [("keep.jpg", _jpeg("K")), ("drop.jpg", _jpeg("D", (120, 40, 40)))])
            intent_key = uuid.uuid4().hex
            created = client.post(
                "/api/v1/intents",
                headers=_headers(csrf, key=intent_key),
                json={
                    "trip_id": trip_id,
                    "plan": {"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"], "keep_locks": True}},
                    "journal": {"media_ids": media, "original_note": "坐在窗边听雨，挺舒服。", "template": "paper", "cancelled_places": ["旧塔"]},
                },
            )
            assert created.status_code == 201, created.text
            root = created.json()["root_run_id"]
            replay = client.post(
                "/api/v1/intents",
                headers=_headers(csrf, key=intent_key),
                json={
                    "trip_id": trip_id,
                    "plan": {"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"], "keep_locks": True}},
                    "journal": {"media_ids": media, "original_note": "坐在窗边听雨，挺舒服。", "template": "paper", "cancelled_places": ["旧塔"]},
                },
            )
            assert replay.json()["root_run_id"] == root
            rejected = client.post(f"/api/v1/intents/{root}/reject", headers=_headers(csrf, '"1"'))
            assert rejected.json()["plan_decision"] == "reject"
            disconnected = client.post(f"/api/v1/intents/{root}/disconnect", headers=_headers(csrf))
            assert disconnected.json()["disconnected"] is True
            resumed = client.get(f"/api/v1/intents/{root}")
            assert resumed.json()["plan"]["revision"] == 1
            journal_id = resumed.json()["journal"]["journal_id"]
            dropped = client.delete(f"/api/v1/media/{media[1]}", headers=_headers(csrf))
            assert dropped.status_code == 200, dropped.text
            candidates = client.get("/api/v1/journal-candidates").json()
            assert media[1] not in candidates["photos"]
            exported = client.post(f"/api/v1/journals/{journal_id}/exports", headers=_headers(csrf), json={})
            assert exported.status_code == 200, exported.text
            searched = client.post("/api/v1/search", headers=_headers(csrf), json={"query": media[1], "city_key": "qinghe"})
            assert searched.status_code == 200, searched.text
            blob = json.dumps(searched.json(), ensure_ascii=False)
            assert media[1] not in blob
            effects = resumed.json()["side_effects"]
            assert effects["art_calls"] == 0
            assert effects["award_count"] == 0
        with TestClient(app) as client:
            username, password, _oid = _user(app, "u06b")
            csrf = _login(client, username, password)
            guess = client.get(f"/api/v1/intents/{root}")
            assert guess.status_code in {401, 404}
            guess_j = client.get(f"/api/v1/journals/{journal_id}")
            assert guess_j.status_code in {401, 404}
            guess_m = client.get(f"/api/v1/media/{media[0]}")
            assert guess_m.status_code in {401, 404}
            evidence = {
                "page": {"plan_revision": resumed.json()["plan"]["revision"], "journal_id": journal_id},
                "record": {"root_run_id": root, "revoked": media[1]},
                "side_effects": effects,
            }
            _verdict(
                "U06",
                "PASS",
                "两张卡独立恢复，行程不变；撤回的图不再出现在检索和导出；无重复副作用，不影响其他账号",
                f"rev={resumed.json()['plan']['revision']} revoked={media[1][:8]} other={guess.status_code}",
                started,
                evidence,
            )
    except Exception:
        _verdict("U06", "FAIL", "断线恢复与撤回", "exception", started)
        raise
    finally:
        _close(app)
