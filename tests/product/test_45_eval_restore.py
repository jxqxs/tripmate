"""数据库备份恢复演练。停 worker 后 dump 到隔离库，登录读回行程手账，再重放撤销清单。不覆盖源库，不访问途牛实网。"""
import hashlib
import json
import os
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.ai.transport import FixtureTransport
from app.core.settings import ROOT
from app.main import create_app
from app.services.accounts import provision_user

ARTIFACTS = ROOT / "var" / "test-artifacts" / "evals"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
CONTAINER = "tripmate_postgres"
SOURCE_DB = "tripmate"
RESTORE_DB = "tripmate_restore_drill"
NOTE = "窗边听雨，恢复演练。"


def _env(database_url: str) -> dict[str, str]:
    """作用：恢复演练用的 fixture 环境。
    输入：database_url 为当前库地址。
    输出：环境字典。不改 config.ini。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture-restore"
    env["DATABASE_URL"] = database_url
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


def _db_name(url: str) -> str:
    """作用：从地址取出库名。
    输入：url。
    输出：库名。
    """
    return urlsplit(url).path.lstrip("/")


def _with_db(url: str, name: str) -> str:
    """作用：换成另一个库名，保留主机和账号。
    输入：url、name。
    输出：新地址。
    """
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, parts.fragment))


def _docker(*args: str, stdin=None, check: bool = True) -> subprocess.CompletedProcess:
    """作用：在数据库容器里执行命令。
    输入：容器参数；stdin 为可选字节。
    输出：完成结果。失败时抛出，不带连接串。
    """
    result = subprocess.run(
        ["docker", "exec", "-i", CONTAINER, *args],
        input=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip() or f"exit {result.returncode}"
        raise RuntimeError(detail[:500])
    return result


def _worker_running() -> bool:
    """作用：是否还有 TripMate worker 进程。
    输入：无。
    输出：有则为真。
    """
    result = subprocess.run(["ps", "-eo", "args="], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
    lines = result.stdout.splitlines() if result.returncode == 0 else []
    return any("app.worker" in line or "tripmate.worker" in line for line in lines)


def _drop_restore_db() -> None:
    """作用：删掉隔离恢复库。不得删源库。
    输入：无。
    输出：无。
    """
    sql = f"DROP DATABASE IF EXISTS {RESTORE_DB} WITH (FORCE);"
    _docker("psql", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", sql)


@pytest.mark.restore
def test_postgres_backup_restore_drill():
    """作用：源库 dump 后恢复到隔离库，核对手账仍在、已删行程不回潮。
    输入：无。
    输出：无。写入 restore.json。
    """
    load_dotenv(ROOT / "document" / ".env", override=False)
    source_url = os.environ["DATABASE_URL"]
    assert _db_name(source_url) == SOURCE_DB
    assert RESTORE_DB != SOURCE_DB
    restore_url = _with_db(source_url, RESTORE_DB)
    assert _db_name(restore_url) == RESTORE_DB

    started = time.perf_counter()
    dump_path: Path | None = None
    source_app = None
    restore_app = None
    payload = {
        "case_id": "RESTORE",
        "profile": "fixture",
        "tested_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "status": "FAIL",
        "expected": "停 worker 后备份源库，恢复到隔离库。登录可读同一手账和 PNG。已删除旅行保持 404。撤销清单重放后仍生效。不覆盖源库。",
        "note": "观察值。转储文件不入库、不进制品。途牛实网未访问。",
        "source_db": SOURCE_DB,
        "restore_db": RESTORE_DB,
        "worker_stopped": not _worker_running(),
        "overwrote_source": False,
    }
    try:
        assert payload["worker_stopped"], "worker still running"
        source_app = create_app(env=_env(source_url), use_dotenv=False, transport=FixtureTransport())
        username = f"restore-{uuid.uuid4().hex[:8]}"
        password = "jia-pass"
        provision_user(source_app.state.runtime.engine, username, password)
        with TestClient(source_app) as client:
            login = client.post("/api/v1/sessions", json={"username": username, "password": password})
            assert login.status_code == 200, login.text
            csrf = login.json()["csrf_token"]
            trip = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "恢复演练"})
            assert trip.status_code == 200, trip.text
            trip_id = trip.json()["trip_id"]
            plan = client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"sample": "qinghe"})
            assert plan.status_code == 200, plan.text
            journal = client.post(
                "/api/v1/journals",
                headers=_headers(csrf),
                json={"original_note": NOTE, "template": "paper", "trip_id": trip_id},
            )
            assert journal.status_code == 201, journal.text
            journal_id = journal.json()["journal_id"]
            png = client.get(f"/api/v1/journals/{journal_id}/png")
            assert png.status_code == 200 and png.content.startswith(PNG_MAGIC)
            deleted = client.delete(f"/api/v1/trips/{trip_id}", headers=_headers(csrf))
            assert deleted.status_code == 200, deleted.text
            request_id = deleted.json()["request_id"]
            assert client.get(f"/api/v1/trips/{trip_id}").status_code == 404
            before = client.get(f"/api/v1/privacy/requests/{request_id}")
            assert before.status_code == 200, before.text
            before_items = {item["object_type"]: item["status"] for item in before.json()["items"]}
        _close(source_app)
        source_app = None

        handle, dump_name = tempfile.mkstemp(prefix="tm-restore-", suffix=".dump")
        os.close(handle)
        dump_path = Path(dump_name)
        dump_path.chmod(0o600)
        dumped = _docker("pg_dump", "-U", "postgres", "-d", SOURCE_DB, "-Fc")
        dump_path.write_bytes(dumped.stdout)
        payload["dump_bytes"] = dump_path.stat().st_size
        payload["dump_sha256"] = hashlib.sha256(dump_path.read_bytes()).hexdigest()

        _drop_restore_db()
        _docker("createdb", "-U", "postgres", "-O", "tripmate", RESTORE_DB)
        restored = _docker(
            "pg_restore",
            "-U",
            "postgres",
            "-d",
            RESTORE_DB,
            "--exit-on-error",
            stdin=dump_path.read_bytes(),
        )
        payload["restore_warnings"] = restored.stderr.decode("utf-8", "replace").strip()[:200]

        restore_app = create_app(env=_env(restore_url), use_dotenv=False, transport=FixtureTransport())
        with TestClient(restore_app) as client:
            login = client.post("/api/v1/sessions", json={"username": username, "password": password})
            assert login.status_code == 200, login.text
            csrf = login.json()["csrf_token"]
            page = client.get(f"/api/v1/journals/{journal_id}")
            assert page.status_code == 200, page.text
            assert NOTE in (page.json().get("original_note") or "")
            png = client.get(f"/api/v1/journals/{journal_id}/png")
            assert png.status_code == 200 and png.content.startswith(PNG_MAGIC)
            assert client.get(f"/api/v1/trips/{trip_id}").status_code == 404
            assert client.get(f"/api/v1/trips/{trip_id}/plan").status_code == 404
            privacy = client.get(f"/api/v1/privacy/requests/{request_id}")
            assert privacy.status_code == 200, privacy.text
            after_items = {item["object_type"]: item["status"] for item in privacy.json()["items"]}
            assert after_items == before_items
            replay = client.post(f"/api/v1/privacy/requests/{request_id}/run", headers=_headers(csrf))
            assert replay.status_code == 200, replay.text
            replay_items = {item["object_type"]: item["status"] for item in replay.json()["items"]}
            assert replay_items == before_items
            assert client.get(f"/api/v1/trips/{trip_id}").status_code == 404
            still = client.get(f"/api/v1/journals/{journal_id}")
            assert still.status_code == 200
            assert NOTE in (still.json().get("original_note") or "")
        payload.update(
            {
                "status": "PASS",
                "trip_id": trip_id,
                "journal_id": journal_id,
                "request_id": request_id,
                "privacy_items": after_items,
                "trip_after_restore": 404,
                "journal_after_restore": 200,
                "revocation_replayed": True,
            }
        )
    except Exception as exc:
        payload["error"] = type(exc).__name__
        raise
    finally:
        if restore_app is not None:
            _close(restore_app)
        if source_app is not None:
            _close(source_app)
        _drop_restore_db()
        if dump_path is not None and dump_path.exists():
            dump_path.unlink()
        payload["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        payload["dump_removed"] = dump_path is None or not dump_path.exists()
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        (ARTIFACTS / "restore.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        assert payload["status"] == "PASS"
