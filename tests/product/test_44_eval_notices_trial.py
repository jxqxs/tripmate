"""地图/字体/隐私告知，以及 5 人试用准备。不访问途牛实网，不把口令写入制品。"""
import json
import os
import stat
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.ai.transport import FixtureTransport
from app.core.settings import ROOT
from app.main import create_app
from app.services.accounts import provision_user

ARTIFACTS = ROOT / "var" / "test-artifacts" / "evals"
PRIVATE = ROOT / "var" / "v5" / "private"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
TRIAL_COUNT = 5


def _env(environment: str = "invite") -> dict[str, str]:
    """作用：受邀试用环境。
    输入：environment。
    输出：环境字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = environment
    return env


def _close(app) -> None:
    """作用：关闭连接。
    输入：app。
    输出：无。
    """
    if getattr(app.state.runtime, "pool", None) is not None:
        app.state.runtime.pool.close()
    app.state.runtime.engine.dispose()


def _headers(csrf: str) -> dict[str, str]:
    """作用：写请求头。
    输入：csrf。
    输出：请求头。
    """
    return {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}


def test_notices_map_font_privacy():
    """作用：核对公开告知不宣称底图、写明字体和隐私边界。
    输入：无。
    输出：无。写入 notices.json。
    """
    started = time.perf_counter()
    app = create_app(env=_env("invite-notice"), use_dotenv=False, transport=FixtureTransport())
    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/notices")
            assert response.status_code == 200, response.text
            body = response.json()
            blob = json.dumps(body, ensure_ascii=False)
            assert "postgresql://" not in blob and "sk-" not in blob
            assert body["map"]["client_tiles"] is False
            assert body["map"]["js_api"] is False
            assert body["map"]["tile_cache"] is False
            assert body["scope"]["no_booking"] is True
            assert body["privacy"]["location_default"] is False
            assert any("OFL" in item["license"] or "Font" in item["license"] for item in body["fonts"]["ui"])
            session = client.get("/api/v1/sessions/current")
            assert session.status_code == 401
        payload = {
            "case_id": "NOTICES",
            "profile": "fixture",
            "tested_at": datetime.now(timezone.utc).astimezone().isoformat(),
            "status": "PASS",
            "expected": "告知可公开读取。不宣称客户端底图或瓦片缓存。写明字体许可、隐私默认关闭、费用上限。",
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
            "notice": body,
        }
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        (ARTIFACTS / "notices.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        _close(app)


def test_trial_accounts_and_dry_run():
    """作用：准备 5 个试用账号并走通新建、改活动、导出手账。不把口令写入制品。
    输入：无。
    输出：无。写入 trial.json；口令只写 0600 私有文件。
    """
    load_dotenv(ROOT / "document" / ".env", override=False)
    started = time.perf_counter()
    app = create_app(env=_env("invite"), use_dotenv=False, transport=FixtureTransport())
    accounts = []
    try:
        PRIVATE.mkdir(parents=True, exist_ok=True)
        lines = ["# TripMate invited trial. Do not commit."]
        for index in range(1, TRIAL_COUNT + 1):
            username = f"trial-{index:02d}"
            password = uuid.uuid4().hex
            try:
                provision_user(app.state.runtime.engine, username, password)
            except Exception:
                username = f"trial-{index:02d}-{uuid.uuid4().hex[:6]}"
                provision_user(app.state.runtime.engine, username, password)
            accounts.append(username)
            lines.append(f"{username}\t{password}")
        secret = PRIVATE / "trial-accounts.txt"
        secret.write_text("\n".join(lines) + "\n", encoding="utf-8")
        secret.chmod(stat.S_IRUSR | stat.S_IWUSR)
        assert secret.stat().st_mode & 0o077 == 0

        username = accounts[0]
        password = lines[1].split("\t", 1)[1]
        with TestClient(app) as client:
            login = client.post("/api/v1/sessions", json={"username": username, "password": password})
            assert login.status_code == 200, login.text
            csrf = login.json()["csrf_token"]
            refreshed = client.get("/api/v1/sessions/current")
            assert refreshed.status_code == 200
            csrf = refreshed.json()["csrf_token"]
            trip = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "试用行程"})
            assert trip.status_code == 200, trip.text
            trip_id = trip.json()["trip_id"]
            plan = client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"sample": "qinghe"})
            assert plan.status_code == 200, plan.text
            proposal = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"], "keep_locks": True}},
            )
            assert proposal.status_code == 200, proposal.text
            decided = client.post(
                f"/api/v1/proposals/{proposal.json()['proposal_id']}/decisions",
                headers={**_headers(csrf), "If-Match": '"1"'},
                json={
                    "decision": "accept",
                    "base_revision": 1,
                    "preview_ref": proposal.json()["preview_ref"],
                },
            )
            assert decided.status_code == 200, decided.text
            names = [item["id"] for item in client.get(f"/api/v1/trips/{trip_id}/plan").json()["plan"]["activities"]]
            assert "old_tower" not in names
            journal = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={"original_note": "试用：改掉旧塔后写下这一页。", "template": "paper", "trip_id": trip_id},
            )
            assert journal.status_code == 201, journal.text
            png = client.get(f"/api/v1/journals/{journal.json()['journal_id']}/png")
            assert png.status_code == 200 and png.content.startswith(PNG_MAGIC)
            dry_run = {
                "username": username,
                "trip_id": trip_id,
                "revision": decided.json()["revision"],
                "journal_id": journal.json()["journal_id"],
                "png_bytes": len(png.content),
            }
        payload = {
            "case_id": "TRIAL",
            "profile": "fixture",
            "tested_at": datetime.now(timezone.utc).astimezone().isoformat(),
            "status": "READY",
            "expected": "5 个受邀账号可登录。脚本：新建行程、改一个活动、导出手账。至少 4 人独立完成才算试用通过。",
            "note": "工程侧已准备账号并完成 1 次接口干跑。真人完成数仍为 0，不把准备当成 5 人试用通过。",
            "accounts": accounts,
            "password_file": "var/v5/private/trial-accounts.txt",
            "password_mode": oct(secret.stat().st_mode & 0o777),
            "human_completions": 0,
            "human_target": 4,
            "invited": TRIAL_COUNT,
            "dry_run": dry_run,
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        (ARTIFACTS / "trial.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        assert payload["human_completions"] == 0
        assert len(accounts) == TRIAL_COUNT
    finally:
        _close(app)
