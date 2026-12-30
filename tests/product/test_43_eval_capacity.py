"""Fixture 并发容量。1/5/10 路会话跑同一套对话、查询、行程、手账。不访问途牛实网。"""
import asyncio
import json
import os
import time
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from httpx import ASGITransport

from app.ai.transport import FixtureTransport
from app.core.settings import ROOT
from app.main import create_app
from app.services.accounts import provision_user

ARTIFACTS = ROOT / "var" / "test-artifacts" / "evals"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
TIERS = (1, 5, 10)
SAMPLES = 30
MAX_ATTEMPTS = 40


def _pct(values: list[float], p: float) -> float | None:
    """作用：计算分位数。
    输入：values 为样本；p 为百分位。
    输出：分位值。空列表为空。
    """
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((p / 100) * (len(ordered) - 1)))))
    return round(ordered[index], 1)


def _stats(values: list[float]) -> dict:
    """作用：汇总一组耗时。
    输入：values 为毫秒。
    输出：计数和分位。
    """
    return {
        "n": len(values),
        "p50_ms": _pct(values, 50),
        "p95_ms": _pct(values, 95),
        "max_ms": round(max(values), 1) if values else None,
    }


def _env() -> dict[str, str]:
    """作用：容量评测用的 fixture 环境。
    输入：无。
    输出：环境字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture-cap"
    return env


def _close(app) -> None:
    """作用：关闭连接。
    输入：app。
    输出：无。
    """
    if getattr(app.state.runtime, "pool", None) is not None:
        app.state.runtime.pool.close()
    app.state.runtime.engine.dispose()


async def _timed(client: httpx.AsyncClient, method: str, path: str, **kwargs) -> tuple[httpx.Response, float]:
    """作用：发一次请求并记下耗时。
    输入：client、方法、路径和请求参数。
    输出：响应和毫秒。
    """
    started = time.perf_counter()
    response = await getattr(client, method)(path, **kwargs)
    return response, (time.perf_counter() - started) * 1000


async def _one_session(app, client: httpx.AsyncClient, index: int, queued_ms: float) -> dict:
    """作用：跑完一轮对话、查询、行程和手账。
    输入：app、client、样本序号、排队毫秒。
    输出：耗时和成败。
    """
    username = f"cap-{index:03d}-{uuid.uuid4().hex[:6]}"
    password = "jia-pass"
    await asyncio.to_thread(provision_user, app.state.runtime.engine, username, password)
    row = {
        "index": index,
        "ok": False,
        "error": None,
        "queue_ms": round(queued_ms, 1),
        "login_ms": None,
        "first_card_ms": None,
        "lookup_ms": None,
        "plan_ms": None,
        "db_ms": None,
        "first_editable_ms": None,
        "export_ms": None,
    }
    try:
        login, row["login_ms"] = await _timed(client, "post", "/api/v1/sessions", json={"username": username, "password": password})
        if login.status_code != 200:
            row["error"] = f"login:{login.status_code}"
            return row
        csrf = login.json()["csrf_token"]

        def headers():
            return {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}

        chat, row["first_card_ms"] = await _timed(
            client,
            "post",
            "/api/v1/turns",
            headers=headers(),
            json={"text": "先看看今天天气，先不改行程。", "persona": "gentle"},
        )
        if chat.status_code != 200 or not (chat.json().get("text") or "").strip():
            row["error"] = f"chat:{chat.status_code}"
            return row
        weather, row["lookup_ms"] = await _timed(
            client,
            "post",
            "/api/v1/lookups",
            headers=headers(),
            json={"operation": "weather", "params": {"city": "990100", "date": "2026-12-19", "extensions": "all"}},
        )
        if weather.status_code != 200 or weather.json().get("status") not in {"ok", "empty", "partial"}:
            row["error"] = f"lookup:{weather.status_code}:{weather.json().get('status')}"
            return row
        trip, _trip_ms = await _timed(client, "post", "/api/v1/trips", headers=headers(), json={"title": "容量评测"})
        if trip.status_code != 200:
            row["error"] = f"trip:{trip.status_code}"
            return row
        trip_id = trip.json()["trip_id"]
        plan, row["plan_ms"] = await _timed(
            client,
            "post",
            f"/api/v1/trips/{trip_id}/plan",
            headers=headers(),
            json={"sample": "qinghe"},
        )
        if plan.status_code != 200 or plan.json().get("revision") != 1:
            row["error"] = f"plan:{plan.status_code}"
            return row
        page, row["db_ms"] = await _timed(client, "get", f"/api/v1/trips/{trip_id}/plan")
        if page.status_code != 200:
            row["error"] = f"db:{page.status_code}"
            return row
        journal, row["first_editable_ms"] = await _timed(
            client,
            "post",
            "/api/v1/journals",
            headers=headers(),
            json={"original_note": "窗边听雨，先记下。", "template": "paper"},
        )
        if journal.status_code != 201 or journal.json().get("level") not in {"L3", "L2", "L1"}:
            row["error"] = f"journal:{journal.status_code}:{journal.json().get('level')}"
            return row
        png, row["export_ms"] = await _timed(client, "get", f"/api/v1/journals/{journal.json()['journal_id']}/png")
        if png.status_code != 200 or not png.content.startswith(PNG_MAGIC):
            row["error"] = f"png:{png.status_code}"
            return row
        row["ok"] = True
        for key in ("login_ms", "first_card_ms", "lookup_ms", "plan_ms", "db_ms", "first_editable_ms", "export_ms"):
            row[key] = round(row[key], 1)
        return row
    except Exception as exc:
        row["error"] = type(exc).__name__
        return row


async def _run_tier(app, concurrency: int) -> dict:
    """作用：在给定并发下收集至少 30 条成功样本。
    输入：app、concurrency。
    输出：该档汇总。
    """
    started = time.perf_counter()
    sem = asyncio.Semaphore(concurrency)
    samples: list[dict] = []

    async def worker(index: int) -> None:
        wait_started = time.perf_counter()
        async with sem:
            queued_ms = (time.perf_counter() - wait_started) * 1000
            transport = ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=60.0) as client:
                row = await _one_session(app, client, index, queued_ms)
            row["concurrency"] = concurrency
            samples.append(row)

    await asyncio.gather(*[worker(index) for index in range(1, SAMPLES + 1)])
    extra = SAMPLES
    while sum(1 for item in samples if item.get("ok")) < SAMPLES and extra < MAX_ATTEMPTS:
        extra += 1
        await worker(extra)
    successes = [item for item in samples if item.get("ok")]
    failures = [item for item in samples if not item.get("ok")]
    keys = ("queue_ms", "login_ms", "first_card_ms", "lookup_ms", "plan_ms", "db_ms", "first_editable_ms", "export_ms")
    metrics = {key: _stats([float(item[key]) for item in successes if item.get(key) is not None]) for key in keys}
    return {
        "concurrency": concurrency,
        "attempts": len(samples),
        "success": len(successes),
        "fail": len(failures),
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
        "metrics": metrics,
        "failures": [{"index": item["index"], "error": item.get("error")} for item in failures],
        "samples": successes,
    }


@pytest.mark.capacity
def test_fixture_capacity_1_5_10():
    """作用：用模拟供应商记录 1、5、10 路并发的排队和导出延迟。
    输入：无。
    输出：无。写入 capacity.json。
    """
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        tiers = []
        for concurrency in TIERS:
            tiers.append(asyncio.run(_run_tier(app, concurrency)))
        ok = all(tier["success"] >= SAMPLES for tier in tiers)
        payload = {
            "case_id": "CAPACITY",
            "profile": "fixture",
            "tested_at": datetime.now(timezone.utc).astimezone().isoformat(),
            "status": "PASS" if ok else "FAIL",
            "expected": "每档至少 30 条成功样本；记录排队、首张卡、首次可编辑、导出和数据库延迟。不使用途牛实账号",
            "note": "观察值，不承诺可承载人数。业务连接池 4+4，检查点池最大 4。",
            "tiers": [
                {
                    "concurrency": tier["concurrency"],
                    "attempts": tier["attempts"],
                    "success": tier["success"],
                    "fail": tier["fail"],
                    "elapsed_ms": tier["elapsed_ms"],
                    "metrics": tier["metrics"],
                    "failures": tier["failures"],
                }
                for tier in tiers
            ],
        }
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        (ARTIFACTS / "capacity.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        assert ok, json.dumps({tier["concurrency"]: {"success": tier["success"], "fail": tier["fail"], "failures": tier["failures"][:5]} for tier in tiers}, ensure_ascii=False)
    finally:
        _close(app)
