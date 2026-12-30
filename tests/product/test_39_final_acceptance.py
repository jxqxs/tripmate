"""M11 验收。

A11
要测试什么：
    示范旅行：登录、记忆确认、查票、排程、到访、取消、探索、选片、编辑、导出、跨会话回忆。
    新旧预算、锁定返程、照片来源、未到访地点和个人记忆。
输入什么：
    青禾市样例、三张照片、原句「坐在窗边听雨，挺舒服。」
正确输出是什么：
    确认后费用 94000，返程锁定，visited 无旧塔，重开能引用听雨原句。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m11/A11.json。
结论是什么：
    以实际断言为准。

B11
要测试什么：
    确认提案、发奖、导出手账中断后恢复各只一次。
    乙猜甲的资源 ID 被拒。删除旅行后立即查授权和搜索，拨钟后清理与备份轮换，重复执行安全。
输入什么：
    两账号、同一幂等键重放、删除旅行并推进测试时钟。
正确输出是什么：
    重放不升版本、不重复发奖；乙为 404；活动存储与备份按期清理。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m11/B11.json。
结论是什么：
    以实际断言为准。

X11
要测试什么：
    同时改行程与做手账，拒绝提案并断开 SSE。恢复后计划旧版、手账可打开，无重复副作用。
输入什么：
    POST /intents，拒绝，断开，再 GET 同一 root_run_id。
正确输出是什么：
    计划 revision 1，手账可导出，art/award/reminder 均为 0，两卡同一根任务。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m11/X11.json。
结论是什么：
    以实际断言为准。
"""
import json  # 验收 JSON
import os  # 阶段环境
import time  # 耗时
import uuid  # 用户名
from datetime import datetime, timedelta  # 固定时钟
from io import BytesIO  # JPEG
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import text

from app.ai.transport import FixtureTransport
from app.core.settings import ROOT
from app.main import create_app
from app.services.accounts import provision_user

ARTIFACTS = ROOT / "var" / "test-artifacts" / "m11"
ZONE = ZoneInfo("Asia/Shanghai")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float) -> None:
    """作用：写入一条 M11 验收。
    输入：用例编号和结果。
    输出：无。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    payload = {
        "module": "M11",
        "case_id": case_id,
        "profile": "fixture",
        "commit": "none",
        "config_digest": "m11",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "none",
        "status": status,
        "expected": expected,
        "actual": actual,
        "trace_id": None,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _env() -> dict[str, str]:
    """作用：M11 fixture 环境。
    输入：无。
    输出：环境字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _app():
    """作用：创建 M11 应用。
    输入：无。
    输出：应用。
    """
    return create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())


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


def _user(app, prefix="it"):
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


def test_a11_qinghe_journey_and_recall():
    """作用：验收青禾市示范旅行与跨会话回忆。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    steps = {}
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app, "a11")
            csrf = _login(client, username, password)
            proposed = client.post(
                "/api/v1/memories",
                headers=_headers(csrf),
                json={"kind": "preference", "key": "wake_after", "value": "不早起", "scope": "long_term"},
            )
            assert proposed.status_code == 200, proposed.text
            confirmed = client.post(
                f"/api/v1/memories/{proposed.json()['id']}/confirm",
                headers=_headers(csrf),
            )
            assert confirmed.status_code == 200, confirmed.text
            steps["memory"] = proposed.json()["id"]
            trip = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "青禾市两日"})
            trip_id = trip.json()["trip_id"]
            steps["trip"] = trip_id
            seeded = client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"sample": "qinghe"})
            assert seeded.json()["known_fen"] == 102000
            train = client.post(
                "/api/v1/lookups",
                headers=_headers(csrf),
                json={"operation": "train", "params": {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-19"}},
            )
            assert train.status_code == 200, train.text
            assert train.json()["status"] == "ok"
            steps["lookup"] = train.json().get("source_ref") or train.json().get("request_id")
            visited = client.post(
                f"/api/v1/trips/{trip_id}/events",
                headers=_headers(csrf),
                json={"place_id": "park", "kind": "visited", "note": "河岸公园"},
            )
            assert visited.status_code == 200, visited.text
            steps["visit"] = visited.json().get("event_id")
            proposed_plan = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"], "keep_locks": True}},
            )
            assert proposed_plan.json()["status"] == "needs_confirmation"
            accepted = client.post(
                f"/api/v1/proposals/{proposed_plan.json()['proposal_id']}/decisions",
                headers=_headers(csrf, '"1"'),
                json={
                    "decision": "accept",
                    "base_revision": 1,
                    "preview_ref": proposed_plan.json()["preview_ref"],
                },
            )
            assert accepted.status_code == 200, accepted.text
            plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()
            assert plan["revision"] == 2
            assert plan["known_fen"] == 94000
            names = [item["id"] for item in plan["plan"]["activities"]]
            ret = [item for item in plan["plan"]["activities"] if item["id"] == "return_station"][0]
            assert "old_tower" not in names
            assert ret["locked"] is True
            steps["proposal"] = proposed_plan.json()["proposal_id"]
            quest = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf),
                json={
                    "mode": "light",
                    "trigger": "user_request",
                    "trip_id": trip_id,
                    "context": {
                        "scene": "street",
                        "remaining_min": 30,
                        "travel_min": 0,
                        "energy": "high",
                        "evidence": {"place_confirmed": True},
                    },
                },
            )
            assert quest.status_code == 200, quest.text
            assert quest.json()["status"] == "suggested"
            assert quest.json()["plan_writes"] == 0
            steps["quest"] = quest.json()["quest_id"]
            after_quest = client.get(f"/api/v1/trips/{trip_id}/plan").json()
            assert after_quest["revision"] == 2
            files = [
                ("a.jpg", _jpeg("1", (180, 40, 40))),
                ("b.jpg", _jpeg("2", (40, 40, 180))),
                ("c.jpg", _jpeg("3", (40, 160, 80))),
            ]
            uploaded = client.post(
                "/api/v1/media",
                headers=_headers(csrf),
                files=[("files", (name, data, "image/jpeg")) for name, data in files],
            )
            media_ids = [item["media_id"] for item in uploaded.json()["items"] if item["status"] == "ok"]
            assert len(media_ids) == 3
            journal = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={
                    "media_ids": media_ids,
                    "original_note": "坐在窗边听雨，挺舒服。",
                    "template": "paper",
                    "cancelled_places": ["旧塔"],
                },
            )
            assert journal.status_code == 201, journal.text
            assert "旧塔" not in journal.json()["visited_places"]
            edited = client.patch(
                f"/api/v1/journals/{journal.json()['journal_id']}",
                headers=_headers(csrf, '"1"'),
                json={"body": "听了一会儿雨，觉得很放松。"},
            )
            assert edited.json()["body"] == "听了一会儿雨，觉得很放松。"
            exported = client.post(
                f"/api/v1/journals/{journal.json()['journal_id']}/exports",
                headers=_headers(csrf),
                json={},
            )
            assert exported.json()["width"] == 1080
            png = client.get(f"/api/v1/journals/{journal.json()['journal_id']}/png")
            assert png.content[:8] == PNG_MAGIC
            steps["journal"] = journal.json()["journal_id"]
            client.delete("/api/v1/sessions/current", headers=_headers(csrf))
            csrf2 = _login(client, username, password)
            recalled = client.post(
                "/api/v1/memories/ask",
                headers=_headers(csrf2),
                json={"query": "上次哪里让我觉得放松？"},
            )
            assert recalled.status_code == 200, recalled.text
            assert "听雨" in recalled.json()["answer"]
            assert recalled.json().get("source_id") == journal.json()["journal_id"]
            wake = client.get("/api/v1/memories/effective", params={"key": "wake_after", "on_date": "2026-12-21"})
            assert wake.json()["value"] == "不早起"
            memories = client.get("/api/v1/memories").json()
            values = [item.get("value") for item in memories.get("items") or memories.get("memories") or []]
            assert all("好累" not in str(value) for value in values)
            events = client.get(f"/api/v1/trips/{trip_id}/events").json()
            places = [item.get("place_id") or item.get("place_text") for item in events.get("events") or events.get("items") or []]
            assert "old_tower" not in places and "旧塔" not in places
        _verdict(
            "A11",
            "PASS",
            "示范旅行走通：预算 94000、返程锁定、无旧塔到访、跨会话引用听雨",
            f"fen={plan['known_fen']} locked={ret['locked']} recall={recalled.json()['answer'][:12]} steps={list(steps)}",
            started,
        )
        (ARTIFACTS / "A11-steps.json").write_text(json.dumps(steps, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        _verdict("A11", "FAIL", "示范旅行与跨会话回忆", "exception", started)
        raise
    finally:
        _close(app)


def test_b11_replay_isolation_delete_and_backup():
    """作用：验收中断重放、跨账号隔离、删除与备份轮换。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    now = datetime(2026, 12, 21, 12, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    try:
        with TestClient(app) as client:
            user_a, pass_a, _oa = _user(app, "b11a")
            user_b, pass_b, _ob = _user(app, "b11b")
            csrf_a = _login(client, user_a, pass_a)
            trip = client.post("/api/v1/trips", headers=_headers(csrf_a), json={"title": "甲的旅行"})
            trip_id = trip.json()["trip_id"]
            client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf_a), json={"sample": "qinghe"})
            proposed = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf_a),
                json={"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"], "keep_locks": True}},
            )
            decide_key = uuid.uuid4().hex
            first = client.post(
                f"/api/v1/proposals/{proposed.json()['proposal_id']}/decisions",
                headers=_headers(csrf_a, '"1"', decide_key),
                json={"decision": "accept", "base_revision": 1, "preview_ref": proposed.json()["preview_ref"]},
            )
            replay = client.post(
                f"/api/v1/proposals/{proposed.json()['proposal_id']}/decisions",
                headers=_headers(csrf_a, '"1"', decide_key),
                json={"decision": "accept", "base_revision": 1, "preview_ref": proposed.json()["preview_ref"]},
            )
            assert first.status_code == 200 and replay.status_code == 200
            assert first.json()["revision"] == replay.json()["revision"] == 2
            quest = client.post(
                "/api/v1/quests/suggest",
                headers=_headers(csrf_a),
                json={
                    "mode": "light",
                    "trigger": "user_request",
                    "context": {"scene": "street", "remaining_min": 30, "travel_min": 0, "energy": "high", "evidence": {"place_confirmed": True}},
                },
            )
            assert quest.json()["status"] == "suggested", quest.text
            qid = quest.json()["quest_id"]
            award_key = uuid.uuid4().hex
            done = client.post(f"/api/v1/quests/{qid}/actions", headers=_headers(csrf_a, key=award_key), json={"action": "complete"})
            again = client.post(f"/api/v1/quests/{qid}/actions", headers=_headers(csrf_a, key=award_key), json={"action": "complete"})
            assert done.status_code == 200 and again.status_code == 200
            assert again.json().get("awards") == done.json().get("awards")
            uploaded = client.post(
                "/api/v1/media",
                headers=_headers(csrf_a),
                files=[("files", ("p.jpg", _jpeg("P"), "image/jpeg"))],
            )
            media_id = uploaded.json()["items"][0]["media_id"]
            journal = client.post(
                "/api/v1/journals",
                headers=_headers(csrf_a),
                json={"media_ids": [media_id], "original_note": "手账", "template": "paper"},
            )
            jid = journal.json()["journal_id"]
            exp_key = uuid.uuid4().hex
            exp1 = client.post(f"/api/v1/journals/{jid}/exports", headers=_headers(csrf_a, key=exp_key), json={})
            exp2 = client.post(f"/api/v1/journals/{jid}/exports", headers=_headers(csrf_a, key=exp_key), json={})
            assert exp1.status_code == 200 and exp2.status_code == 200
            assert exp1.json()["revision"] == exp2.json()["revision"]
            due = now + timedelta(hours=2)
            client.post("/api/v1/reminders", headers=_headers(csrf_a), json={"due_at": due.isoformat()})
            deleted = client.delete(f"/api/v1/trips/{trip_id}", headers=_headers(csrf_a))
            assert deleted.status_code == 200, deleted.text
            request_id = deleted.json()["request_id"]
            assert client.get(f"/api/v1/trips/{trip_id}").status_code == 404
            consents = client.get("/api/v1/consents")
            assert consents.status_code == 200, consents.text
            searched = client.post("/api/v1/search", headers=_headers(csrf_a), json={"query": "听雨桥", "city_key": "qinghe"})
            assert searched.status_code == 200, searched.text
            body = searched.json()
            blob = json.dumps(body, ensure_ascii=False)
            assert trip_id not in blob
            app.state.runtime.clock = lambda: now + timedelta(hours=25)
            later = client.post(f"/api/v1/privacy/requests/{request_id}/run", headers=_headers(csrf_a))
            assert later.status_code == 200, later.text
            types = {item["object_type"]: item["status"] for item in later.json()["items"]}
            assert types["checkpoints"] == "done"
            assert types["thumbnails"] == "done"
            assert types["exports"] == "done"
            assert types["backup"] == "pending"
            assert later.json()["backups"] and later.json()["backups"][0]["present"] is True
            again_clean = client.post(f"/api/v1/privacy/requests/{request_id}/run", headers=_headers(csrf_a))
            assert again_clean.status_code == 200
            assert {item["object_type"]: item["status"] for item in again_clean.json()["items"]} == types
            app.state.runtime.clock = lambda: now + timedelta(days=8)
            rotated = client.post(f"/api/v1/privacy/requests/{request_id}/run", headers=_headers(csrf_a))
            assert rotated.json()["items"][-1]["object_type"] == "backup"
            assert rotated.json()["items"][-1]["status"] == "done"
            assert rotated.json()["backups"] == []
            client.delete("/api/v1/sessions/current", headers=_headers(csrf_a))
            csrf_b = _login(client, user_b, pass_b)
            assert client.get(f"/api/v1/trips/{trip_id}").status_code == 404
            assert client.get(f"/api/v1/journals/{jid}").status_code == 404 or client.get(f"/api/v1/journals/{jid}").json().get("journal_id") != jid
            guess = client.get(f"/api/v1/privacy/requests/{request_id}")
            assert guess.status_code == 404
            guess_j = client.get(f"/api/v1/journals/{jid}")
            assert guess_j.status_code in {401, 404}
        _verdict(
            "B11",
            "PASS",
            "重放一次、乙隔离、删除后授权可查、24h 清活动存储、7 天轮换备份",
            f"revision={first.json()['revision']} privacy={rotated.json()['status']} backups={len(rotated.json()['backups'])}",
            started,
        )
    except Exception:
        _verdict("B11", "FAIL", "中断、隔离与清理", "exception", started)
        raise
    finally:
        _close(app)


def test_x11_mixed_intent_reject_and_resume():
    """作用：验收混合意图拒绝提案后仍能恢复手账。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    try:
        with TestClient(app) as client:
            username, password, _oid = _user(app, "x11")
            csrf = _login(client, username, password)
            trip = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "混合"})
            trip_id = trip.json()["trip_id"]
            client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"sample": "qinghe"})
            intent_key = uuid.uuid4().hex
            created = client.post(
                "/api/v1/intents",
                headers=_headers(csrf, key=intent_key),
                json={
                    "trip_id": trip_id,
                    "plan": {"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"], "keep_locks": True}},
                    "journal": {"original_note": "坐在窗边听雨，挺舒服。", "template": "paper", "cancelled_places": ["旧塔"]},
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
                    "journal": {"original_note": "坐在窗边听雨，挺舒服。", "template": "paper", "cancelled_places": ["旧塔"]},
                },
            )
            assert replay.json()["root_run_id"] == root
            assert replay.json()["journal"]["journal_id"] == created.json()["journal"]["journal_id"]
            rejected = client.post(
                f"/api/v1/intents/{root}/reject",
                headers=_headers(csrf, '"1"'),
            )
            assert rejected.status_code == 200, rejected.text
            assert rejected.json()["plan_decision"] == "reject"
            disconnected = client.post(f"/api/v1/intents/{root}/disconnect", headers=_headers(csrf))
            assert disconnected.json()["disconnected"] is True
            resumed = client.get(f"/api/v1/intents/{root}")
            assert resumed.status_code == 200, resumed.text
            assert resumed.json()["plan"]["revision"] == 1
            assert resumed.json()["plan"]["known_fen"] == 102000
            assert resumed.json()["journal"]["journal_id"]
            png = client.get(f"/api/v1/journals/{resumed.json()['journal']['journal_id']}/png")
            assert png.content[:8] == PNG_MAGIC
            effects = resumed.json()["side_effects"]
            assert effects["art_calls"] == 0
            assert effects["award_count"] == 0
            assert effects["reminder_count"] == 0
            plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()
            assert plan["revision"] == 1
        _verdict(
            "X11",
            "PASS",
            "拒绝提案后计划仍为第 1 版，手账可打开，无重复发奖提醒或生图",
            f"root={root[:8]} plan={resumed.json()['plan']['revision']} journal={resumed.json()['journal']['level']} effects={effects}",
            started,
        )
    except Exception:
        _verdict("X11", "FAIL", "混合意图与断线恢复", "exception", started)
        raise
    finally:
        _close(app)
