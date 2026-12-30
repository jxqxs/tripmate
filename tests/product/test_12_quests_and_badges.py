"""M08 验收。

A08
要测试什么：
    游戏探索下，30 分钟空闲、任务 10 分钟、无额外路程和费用。
    接受并手动确认；已有 4 个不同街景时第 5 个解锁街角观察员。
    盲盒一键揭晓与内部路线一致。
输入什么：
    写入 4 条历史街景完成。
    建议一条 10 分钟街景，accept 后 confirm。
    再请求盲盒并 reveal。
正确输出是什么：
    建议 minutes=10、extra_cost_fen=0。
    完成后徽章街角观察员。揭晓地点名与内部路线相同。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m08/A08.json。
结论是什么：
    以实际断言为准。

B08
要测试什么：
    连续两次完成只发一次奖励。跳过同主题一周内不再出现。
    只剩 5 分钟且任务至少 10 分钟时不给任务。
    静默和无权限不发主动建议。
输入什么：
    同一任务 complete 两次；skip 后再 suggest；remaining_min=5；
    未授权和 22:30 的 place_confirmed。
正确输出是什么：
    第二次 awards 为空。同主题 empty。街景 empty。主动 empty。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m08/B08.json。
结论是什么：
    以实际断言为准。

X08
要测试什么：
    西湖倒影、泰山时刻、泰山午后、咖啡馆已点或未点、禁拍展馆、未知场景。
    无虚构条件、无直接网络请求、无计划写操作。
    咖啡馆短评只在主动加入后可选。
输入什么：
    互相隔离的账号和固定证据。预先写入青禾市计划。
正确输出是什么：
    西湖含构图；午后无日出；禁拍只给文字；未点单不要求消费；
    加入手账前素材为空；计划仍是版本 1。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m08/X08.json。
结论是什么：
    以实际断言为准。
"""
import json  # 验收结果写成 JSON
import os  # 复制环境后把阶段设为 M08
import time  # 记录耗时
import uuid  # 每次使用新的用户名
from datetime import datetime, timedelta  # 冷却和静默
from zoneinfo import ZoneInfo  # 与业务同一时区

from fastapi.testclient import TestClient  # 登录和奇遇都走应用接口
from sqlalchemy import text  # 取用户编号来写入历史任务

from app.agents.companion.skills.explorer.blind import ROUTE, revealed_route  # 揭晓对照内部路线
from app.core import net  # 断言 Explorer 不出网
from app.core.settings import ROOT  # 验收结果目录相对项目根
from app.main import create_app  # M08 打开奇遇接口
from app.services.accounts import provision_user  # 用例开始前建立账号
from app.services.quests import seed_completed  # 4 条历史街景

ARTIFACTS = ROOT / "var" / "test-artifacts" / "m08"  # A08、B08、X08 的结果目录
ZONE = ZoneInfo("Asia/Shanghai")  # 冻结时钟用
STREET_DONE = ("street_sign", "street_window", "street_shadow", "street_sound")  # 已完成的四条


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float) -> None:
    """作用：把一条 M08 验收写成 JSON。
    输入：case_id、status、expected、actual 为结果；started 为起始时刻。
    输出：无。写入 var/test-artifacts/m08。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)  # 保留同目录里其他结果
    payload = {
        "module": "M08",  # 现场奇遇
        "case_id": case_id,
        "profile": "fixture",
        "commit": "none",
        "config_digest": "m08",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "none",  # 不调用模型
        "status": status,
        "expected": expected,
        "actual": actual,
        "trace_id": None,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _env() -> dict[str, str]:
    """作用：组装 M08 fixture 环境。
    输入：无。
    输出：环境变量字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M08"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _app():
    """作用：创建 M08 应用。
    输入：无。
    输出：FastAPI 应用。
    """
    return create_app(env=_env(), use_dotenv=False)


def _close(app) -> None:
    """作用：关闭检查点连接池和数据库引擎。
    输入：app 为刚创建的应用。
    输出：无。
    """
    app.state.runtime.pool.close()
    app.state.runtime.engine.dispose()


def _login(client: TestClient, username: str, password: str) -> str:
    """作用：登录并取出 CSRF。
    输入：client、username、password。
    输出：CSRF 原文。
    """
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _headers(csrf: str) -> dict[str, str]:
    """作用：组成带 CSRF 和幂等键的请求头。
    输入：csrf 为登录令牌。
    输出：请求头字典。
    """
    return {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}


def _user(app):
    """作用：建立本用例账号。
    输入：app 为应用。
    输出：用户名、口令和编号。
    """
    username = f"ex-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    provision_user(app.state.runtime.engine, username, password)
    with app.state.runtime.engine.connect() as conn:
        owner_id = conn.execute(text("SELECT id FROM app.user_credentials(:username)"), {"username": username}).scalar_one()
    return username, password, owner_id


def _suggest(client, csrf, body: dict):
    """作用：请求一条建议。
    输入：client、csrf、body。
    输出：响应。
    """
    return client.post("/api/v1/quests/suggest", headers=_headers(csrf), json=body)


def _action(client, csrf, quest_id: str, action: str):
    """作用：对任务执行一个动作。
    输入：client、csrf、quest_id、action。
    输出：响应。
    """
    return client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": action})


def test_a08_game_street_milestone_and_blind_box():
    """作用：验收游戏街景第五条和盲盒揭晓。
    输入：无。
    输出：无。通过后写入 A08。
    """
    started = time.perf_counter()
    app = _app()
    username, password, owner_id = _user(app)
    now = datetime(2026, 12, 21, 15, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    try:
        past = now - timedelta(days=8)
        for template_id in STREET_DONE:
            seed_completed(app.state.runtime, owner_id, template_id, past)
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            suggested = _suggest(
                client,
                csrf,
                {
                    "mode": "game",
                    "trigger": "user_request",
                    "context": {
                        "scene": "street",
                        "remaining_min": 30,
                        "travel_min": 0,
                        "energy": "high",
                        "evidence": {"place_confirmed": True},
                    },
                },
            )
            assert suggested.status_code == 200, suggested.text
            body = suggested.json()
            assert body["status"] == "suggested"
            assert body["minutes"] == 10
            assert body["extra_cost_fen"] == 0
            assert body["template_id"] == "street_detail"
            assert body["plan_writes"] == 0
            accepted = _action(client, csrf, body["quest_id"], "accept")
            assert accepted.status_code == 200, accepted.text
            assert accepted.json()["state"] == "taken"
            confirmed = _action(client, csrf, body["quest_id"], "confirm")
            assert confirmed.status_code == 200, confirmed.text
            assert confirmed.json()["state"] == "done"
            titles = [item["title"] for item in confirmed.json()["awards"]]
            assert "街角观察员" in titles, confirmed.text
            badges = client.get("/api/v1/badges", params={"mode": "game"})
            assert badges.status_code == 200, badges.text
            shown = badges.json()["items"]
            assert any(item["title"] == "街角观察员" and item["display"] is True for item in shown)
            boxed = _suggest(
                client,
                csrf,
                {
                    "mode": "game",
                    "trigger": "user_request",
                    "blind_box": True,
                    "context": {
                        "scene": "street",
                        "remaining_min": 120,
                        "remaining_to_return_s": 7200,
                        "return_travel_s": 0,
                        "energy": "high",
                    },
                },
            )
            assert boxed.status_code == 200, boxed.text
            route = boxed.json()["route"]
            assert route["revealed"] is False
            assert route["minutes"] == ROUTE["minutes"]
            assert route["extra_cost_fen"] == 0
            assert route["intensity"] == "light"
            assert all(stop["name"] is None for stop in route["stops"])
            revealed = _action(client, csrf, boxed.json()["quest_id"], "reveal")
            assert revealed.status_code == 200, revealed.text
            got = revealed.json()["route"]
            expect = revealed_route()
            assert got["revealed"] is True
            assert got["stops"] == expect["stops"]
            assert revealed.json()["plan_writes"] == 0
        _verdict(
            "A08",
            "PASS",
            "确认前建议 10 分钟 0 元；第五条街景解锁街角观察员；揭晓与内部路线一致",
            f"template={body['template_id']} awards={titles} stops={[s['name'] for s in got['stops']]}",
            started,
        )
    except Exception:
        _verdict("A08", "FAIL", "游戏街景里程碑和盲盒揭晓", "exception", started)
        raise
    finally:
        _close(app)


def test_b08_idempotent_skip_window_and_proactive():
    """作用：验收双完成、主题冷却、时间窗和主动限制。
    输入：无。
    输出：无。通过后写入 B08。
    """
    started = time.perf_counter()
    app = _app()
    now = datetime(2026, 12, 21, 15, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    try:
        with TestClient(app) as client:
            username, password, owner_id = _user(app)
            past = now - timedelta(days=8)
            for template_id in STREET_DONE:
                seed_completed(app.state.runtime, owner_id, template_id, past)
            csrf = _login(client, username, password)
            first = _suggest(
                client,
                csrf,
                {
                    "mode": "game",
                    "context": {"scene": "street", "remaining_min": 30, "travel_min": 0, "energy": "high"},
                },
            )
            assert first.status_code == 200, first.text
            quest_id = first.json()["quest_id"]
            once = _action(client, csrf, quest_id, "complete")
            twice = _action(client, csrf, quest_id, "complete")
            assert once.status_code == 200, once.text
            assert twice.status_code == 200, twice.text
            assert twice.json()["state"] == "done"
            assert any(item["title"] == "街角观察员" for item in once.json()["awards"]), once.text
            assert twice.json()["awards"] == []
        username_s, password_s, _oid_s = _user(app)
        with TestClient(app) as client:
            csrf = _login(client, username_s, password_s)
            skipped = _suggest(
                client,
                csrf,
                {
                    "mode": "light",
                    "context": {"scene": "unknown", "remaining_min": 30, "energy": "high"},
                },
            )
            assert skipped.json()["status"] == "suggested", skipped.text
            assert skipped.json()["theme"] == "generic"
            assert _action(client, csrf, skipped.json()["quest_id"], "skip").status_code == 200
            again = _suggest(
                client,
                csrf,
                {
                    "mode": "light",
                    "context": {"scene": "unknown", "remaining_min": 30, "energy": "high"},
                },
            )
            assert again.json()["status"] == "empty", again.text
            assert any(item["reason"] == "THEME_COOLDOWN" for item in again.json()["filtered"])
        username_t, password_t, _oid_t = _user(app)
        with TestClient(app) as client:
            csrf = _login(client, username_t, password_t)
            tight = _suggest(
                client,
                csrf,
                {
                    "mode": "light",
                    "context": {"scene": "street", "remaining_min": 5, "travel_min": 0, "energy": "high"},
                },
            )
            assert tight.json()["status"] == "empty", tight.text
            assert any(item["reason"] == "TOO_LONG" for item in tight.json()["filtered"])
            assert tight.json().get("quest") is None
        username_b, password_b, _oid = _user(app)
        with TestClient(app) as client:
            csrf = _login(client, username_b, password_b)
            silent = _suggest(
                client,
                csrf,
                {
                    "mode": "natural",
                    "trigger": "place_confirmed",
                    "context": {"scene": "lake", "remaining_min": 30, "energy": "high", "evidence": {"place_confirmed": True}},
                },
            )
            assert silent.json()["status"] == "empty", silent.text
            assert any(item["reason"] == "NO_CONSENT" for item in silent.json()["filtered"])
            opened = client.patch("/api/v1/consents", headers={"X-CSRF-Token": csrf}, json={"proactive": True})
            assert opened.status_code == 200, opened.text
            app.state.runtime.clock = lambda: datetime(2026, 12, 21, 22, 30, tzinfo=ZONE)
            quiet = _suggest(
                client,
                csrf,
                {
                    "mode": "natural",
                    "trigger": "place_confirmed",
                    "context": {"scene": "lake", "remaining_min": 30, "energy": "high", "evidence": {"place_confirmed": True}},
                },
            )
            assert quiet.json()["status"] == "empty", quiet.text
            assert any(item["reason"] == "QUIET" for item in quiet.json()["filtered"])
        _verdict(
            "B08",
            "PASS",
            "双完成只一次奖励；跳过冷却；5 分钟空；静默和无权限不主动建议",
            f"second_awards={twice.json()['awards']} skip={again.json()['status']} tight={tight.json()['status']} quiet={quiet.json()['filtered'][0]['reason']}",
            started,
        )
    except Exception:
        _verdict("B08", "FAIL", "幂等、冷却、时间窗和主动限制", "exception", started)
        raise
    finally:
        _close(app)


def test_x08_scene_matrix_no_network_no_plan_write():
    """作用：验收各场景条件、不出网、不写计划、短评自愿入账。
    输入：无。
    输出：无。通过后写入 X08。
    """
    started = time.perf_counter()
    app = _app()
    now = datetime(2026, 12, 21, 15, 0, tzinfo=ZONE)
    app.state.runtime.clock = lambda: now
    before_net = net.external_requests
    notes = []
    try:
        with TestClient(app) as client:
            username, password, _owner = _user(app)
            csrf = _login(client, username, password)
            created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "青禾市两日"})
            trip_id = created.json()["trip_id"]
            seeded = client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"sample": "qinghe"})
            assert seeded.status_code == 200, seeded.text
            revision = seeded.json()["revision"]
            lake = _suggest(
                client,
                csrf,
                {
                    "mode": "light",
                    "context": {
                        "scene": "lake",
                        "poi_id": "west_lake",
                        "remaining_min": 30,
                        "energy": "high",
                        "evidence": {"place_confirmed": True, "reflection_visible": True, "photo_ok": True, "at_water": True},
                    },
                },
            )
            assert lake.json()["template_id"] == "west_lake_reflection", lake.text
            assert lake.json()["photo"]["composition"]
            notes.append("west_lake_composition")
            mountain_ok = _suggest(
                client,
                csrf,
                {
                    "mode": "light",
                    "context": {
                        "scene": "mountain",
                        "poi_id": "taishan",
                        "remaining_min": 30,
                        "energy": "high",
                        "evidence": {"place_confirmed": True, "sunrise_window": True},
                    },
                },
            )
            assert mountain_ok.json()["template_id"] == "taishan_sunrise", mountain_ok.text
            notes.append("taishan_sunrise")
        username_m, password_m, _oid = _user(app)
        with TestClient(app) as client:
            csrf = _login(client, username_m, password_m)
            afternoon = _suggest(
                client,
                csrf,
                {
                    "mode": "light",
                    "context": {
                        "scene": "mountain",
                        "poi_id": "taishan",
                        "remaining_min": 30,
                        "energy": "high",
                        "evidence": {"place_confirmed": True, "sunrise_window": False},
                    },
                },
            )
            assert afternoon.json()["template_id"] == "taishan_color", afternoon.text
            assert "日出" not in (afternoon.json()["prompt"] or "")
            notes.append("taishan_afternoon")
        username_c, password_c, _oid = _user(app)
        with TestClient(app) as client:
            csrf = _login(client, username_c, password_c)
            taste = _suggest(
                client,
                csrf,
                {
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
            body = taste.json()
            assert body["template_id"] == "cafe_taste", taste.text
            assert body["scores"]["total"] == 0.765
            finished = _action(client, csrf, body["quest_id"], "complete")
            assert finished.status_code == 200, finished.text
            empty = client.get(f"/api/v1/quests/{body['quest_id']}/materials")
            assert empty.json()["items"] == []
            joined = client.post(
                f"/api/v1/quests/{body['quest_id']}/materials",
                headers=_headers(csrf),
                json={"kind": "note", "text": "有点酸", "rating": 8, "join_journal": True},
            )
            assert joined.status_code == 200, joined.text
            assert joined.json()["joined"] is True
            assert joined.json()["items"][0]["rating"] == 8
            notes.append("cafe_join")
        username_n, password_n, _oid = _user(app)
        with TestClient(app) as client:
            csrf = _login(client, username_n, password_n)
            unpaid = _suggest(
                client,
                csrf,
                {
                    "mode": "light",
                    "context": {
                        "scene": "cafe",
                        "remaining_min": 30,
                        "energy": "high",
                        "evidence": {"ordered_drink": False},
                    },
                },
            )
            assert unpaid.json()["template_id"] == "cafe_detail", unpaid.text
            assert unpaid.json()["extra_cost_fen"] == 0
            notes.append("cafe_no_order")
        username_u, password_u, _oid = _user(app)
        with TestClient(app) as client:
            csrf = _login(client, username_u, password_u)
            museum = _suggest(
                client,
                csrf,
                {
                    "mode": "light",
                    "context": {
                        "scene": "museum",
                        "remaining_min": 30,
                        "energy": "high",
                        "exclusions": ["photo"],
                        "evidence": {"place_confirmed": True, "shooting_rule": "forbidden", "photo_ok": False},
                    },
                },
            )
            assert museum.json()["template_id"] == "museum_pause", museum.text
            assert museum.json()["photo"] is None
            assert "拍" not in (museum.json()["prompt"] or "")
            notes.append("museum_text")
            unknown = _suggest(
                client,
                csrf,
                {
                    "mode": "natural",
                    "context": {"scene": "unknown", "remaining_min": 30, "energy": "high"},
                },
            )
            assert unknown.json()["template_id"] == "generic_observe", unknown.text
            notes.append("unknown_generic")
            plan = client.get(f"/api/v1/trips/{trip_id}/plan")
            # trip_id 属于前一个账号，这里应 404，改回原账号核对版本
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            plan = client.get(f"/api/v1/trips/{trip_id}/plan")
            assert plan.status_code == 200, plan.text
            assert plan.json()["revision"] == revision == 1
            calls = app.state.runtime.upstream_calls or {}
        assert net.external_requests == before_net
        assert sum(calls.values()) == 0 if calls else True
        _verdict(
            "X08",
            "PASS",
            "西湖构图、泰山午后无日出、禁拍文字、短评自愿入账、计划不改、不出网",
            f"notes={notes} revision={plan.json()['revision']} net={net.external_requests - before_net}",
            started,
        )
    except Exception:
        _verdict("X08", "FAIL", "场景矩阵与边界", "exception", started)
        raise
    finally:
        _close(app)
