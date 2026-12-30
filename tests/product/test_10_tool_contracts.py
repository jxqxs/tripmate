"""T05–T10 工具专项。T11–T12 保持 BLOCKED，不把实网结果算进模拟通过。"""
import json  # 验收 JSON
import logging  # 检查日志不含哨兵
import os  # 阶段环境
import threading  # T06 并发
import time  # 耗时
import uuid  # 账号
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from app.ai.transport import FixtureTransport
from app.core.settings import ROOT
from app.main import create_app
from app.services.accounts import provision_user
from tests.product.test_09_tuniu_oauth import TuniuMock, _app as oauth_app, _close as oauth_close, _user as oauth_user

ARTIFACTS = ROOT / "var" / "test-artifacts" / "tools"
SENTINEL = "sk-sentinel-t10"
COORD = "31.2301,121.4737"


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float, extra: dict | None = None) -> None:
    """作用：写入一条工具专项验收。
    输入：用例编号和结果。
    输出：无。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    payload = {
        "module": "T",
        "case_id": case_id,
        "profile": "fixture" if case_id not in {"T11", "T12"} else "live",
        "commit": "none",
        "config_digest": "t05-t12",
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
    """作用：M06 fixture 环境。
    输入：无。
    输出：环境字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M06"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _app(trace: Path | None = None):
    """作用：创建工具专项应用。
    输入：trace 可空。
    输出：应用。
    """
    return create_app(env=_env(), use_dotenv=False, transport=FixtureTransport(), trace_path=trace)


def _close(app) -> None:
    """作用：关闭连接。
    输入：app。
    输出：无。
    """
    if getattr(app.state.runtime, "pool", None) is not None:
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


def _headers(csrf: str, key: str | None = None) -> dict[str, str]:
    """作用：CSRF 与幂等键。
    输入：csrf、key。
    输出：请求头。
    """
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


def _user(app, prefix="t"):
    """作用：新账号。
    输入：app、前缀。
    输出：用户名、口令。
    """
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    provision_user(app.state.runtime.engine, username, password)
    return username, password


def _clear_tool_cache(app) -> None:
    """作用：清公共工具缓存。
    输入：app。
    输出：无。
    """
    prefix = f"tm:v5:{app.state.runtime.environment}:tool:"
    for key in app.state.runtime.redis.scan_iter(match=prefix + "*"):
        app.state.runtime.redis.delete(key)


def _lookup(client, csrf, operation, params, key=None):
    """作用：一次规范查询。
    输入：client、csrf、operation、params、key。
    输出：响应。
    """
    return client.post("/api/v1/lookups", headers=_headers(csrf, key), json={"operation": operation, "params": params})


def test_t05_review_blocks_booking_drift_and_cursors():
    """作用：验收远端下单工具、同名、参数漂移和重复游标。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    try:
        with TestClient(app) as client:
            username, password = _user(app, "t05")
            csrf = _login(client, username, password)
            review = client.post(
                "/api/v1/mcp/review",
                headers=_headers(csrf),
                json={
                    "discovered": ["weather", "weather", "createOrder", "searchLowestPriceTrain"],
                    "schemas": {
                        "weather": {"required": ["city", "date"]},
                        "searchLowestPriceTrain": {"required": ["departureCityName", "secret_token"]},
                    },
                    "cursors": ["p1", "p1"],
                },
            )
            assert review.status_code == 200, review.text
            body = review.json()
            assert "createOrder" in body["blocked"]
            assert "weather" in body["allowed"]
            assert "weather" in body["paused"] or "weather" in body["blocked"]
            assert "searchLowestPriceTrain" in body["blocked"]
            assert "searchLowestPriceTrain" in body["paused"]
            assert body["pagination"]["status"] == "stopped"
            assert body["pagination"]["reason"] == "DUPLICATE_CURSOR"
            booked = _lookup(client, csrf, "createOrder", {})
            assert booked.status_code == 403, booked.text
            paused = _lookup(client, csrf, "train", {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-19"})
            assert paused.status_code == 403, paused.text
            app.state.runtime.paused_tools = []
            first = _lookup(client, csrf, "weather", {"city": "990100", "date": "2026-12-19", "page_cursor": "p1"})
            assert first.status_code == 200, first.text
            before = app.state.runtime.upstream_calls.get("weather", 0)
            second = _lookup(client, csrf, "weather", {"city": "990100", "date": "2026-12-19", "page_cursor": "p1"})
            assert second.json()["status"] == "empty"
            assert "DUPLICATE_CURSOR" in second.json()["warnings"]
            assert app.state.runtime.upstream_calls.get("weather", 0) == before
            _verdict(
                "T05",
                "PASS",
                "只批准指定服务同名同结构工具，受影响操作暂停，停止异常翻页，没有订单请求",
                f"blocked={body['blocked']} pagination={body['pagination']['reason']} book={booked.status_code}",
                started,
            )
    except Exception:
        _verdict("T05", "FAIL", "清单复核与翻页", "exception", started)
        raise
    finally:
        _close(app)


def test_t06_channel_lock_and_concurrent_weather():
    """作用：验收 REST/MCP 唯一通道、并发合并和超时不切通道。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    notes = []
    app = _app()
    username, password = _user(app, "t06")
    _clear_tool_cache(app)
    weather = {"city": "990100", "date": "2026-12-19", "extensions": "all"}
    try:
        app.state.runtime.map_channel = "rest"
        app.state.runtime.channel_calls = []
        app.state.runtime.tool_fault = "timeout"
        app.state.runtime.upstream_calls = {}
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            timed = _lookup(client, csrf, "weather", weather)
            assert timed.json()["status"] == "timeout"
            assert timed.json()["channel"] == "rest"
            assert app.state.runtime.channel_calls == ["rest"]
            assert "mcp" not in app.state.runtime.channel_calls
            notes.append(f"rest_timeout={timed.json()['status']} channels={app.state.runtime.channel_calls}")
        _clear_tool_cache(app)
        app.state.runtime.map_channel = "mcp"
        app.state.runtime.channel_calls = []
        app.state.runtime.tool_fault = None
        app.state.runtime.upstream_calls = {}
        results: list[dict] = []
        errors: list[str] = []

        def _one():
            try:
                with TestClient(app) as client:
                    csrf = _login(client, username, password)
                    response = _lookup(client, csrf, "weather", weather)
                    if response.status_code != 200:
                        errors.append(response.text)
                        return
                    results.append(response.json())
            except Exception as exc:
                errors.append(type(exc).__name__)

        workers = [threading.Thread(target=_one), threading.Thread(target=_one)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        assert not errors, errors
        assert len(results) == 2
        assert results[0]["source_ref"] == results[1]["source_ref"]
        assert results[0]["channel"] == "mcp"
        assert app.state.runtime.upstream_calls.get("weather") == 1
        assert set(app.state.runtime.channel_calls) == {"mcp"}
        notes.append(f"mcp_merged={results[0]['source_ref']} calls={app.state.runtime.upstream_calls}")
        _verdict("T06", "PASS", "每次测试只走指定通道，并发合并一次，超时不切通道", "；".join(notes), started)
    except Exception:
        _verdict("T06", "FAIL", "通道锁定与合并", "exception", started)
        raise
    finally:
        _close(app)


def test_t07_oauth_cross_user_expire_cancel_and_handfill():
    """作用：验收串号、过期、取消授权后不再用旧票，并提供手填入口。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    mock = TuniuMock()
    app = oauth_app(True, mock)
    user_a, pass_a = oauth_user(app)
    user_b, pass_b = oauth_user(app)
    try:
        with TestClient(app) as client:
            csrf_a = _login(client, user_a, pass_a)
            started_auth = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf_a}, json={"resource": "train"})
            state = parse_qs(urlsplit(started_auth.json()["authorization_url"]).query)["state"][0]
            client.delete("/api/v1/sessions/current", headers={"X-CSRF-Token": csrf_a})
            csrf_b = _login(client, user_b, pass_b)
            stolen = client.get("/api/v1/oauth/tuniu/callback", params={"state": state, "code": "good-code"})
            assert stolen.status_code == 403, stolen.text
            csrf_a = _login(client, user_a, pass_a)
            started_auth = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf_a}, json={"resource": "train"})
            state = parse_qs(urlsplit(started_auth.json()["authorization_url"]).query)["state"][0]
            denied = client.get("/api/v1/oauth/tuniu/callback", params={"state": state, "error": "access_denied"})
            assert denied.json()["status"] == "not_connected"
            replay = client.get("/api/v1/oauth/tuniu/callback", params={"state": state, "code": "good-code"})
            assert replay.status_code == 400
            started_auth = client.post("/api/v1/oauth/tuniu/start", headers={"X-CSRF-Token": csrf_a}, json={"resource": "train"})
            state = parse_qs(urlsplit(started_auth.json()["authorization_url"]).query)["state"][0]
            key = None
            for item in app.state.runtime.redis.scan_iter(match=f"tm:v5:{app.state.runtime.environment}:oauth:state:*"):
                key = item
            pending = json.loads(app.state.runtime.redis.get(key))
            pending["expires_at"] = "2020-01-01T00:00:00+00:00"
            app.state.runtime.redis.set(key, json.dumps(pending), ex=60)
            expired = client.get("/api/v1/oauth/tuniu/callback", params={"state": state, "code": "good-code"})
            assert expired.status_code == 400, expired.text
        fixture = _app()
        try:
            with TestClient(fixture) as client:
                username, password = _user(fixture, "t07f")
                csrf = _login(client, username, password)
                fixture.state.runtime.tool_fault = "http_401"
                hotel = _lookup(client, csrf, "hotel", {"cityName": "青禾市", "checkIn": "2026-12-19", "checkOut": "2026-12-20"})
                assert hotel.json()["status"] == "not_connected"
                assert hotel.json()["actions"] == ["reconnect", "handfill"]
                _verdict(
                    "T07",
                    "PASS",
                    "拒绝串号和过期回调，不再用旧授权发请求，卡片提供重新连接与手填入口",
                    f"stolen={stolen.status_code} denied={denied.json()['status']} expired={expired.status_code} actions={hotel.json()['actions']}",
                    started,
                )
        finally:
            _close(fixture)
    except Exception:
        _verdict("T07", "FAIL", "OAuth 串号过期取消", "exception", started)
        raise
    finally:
        oauth_close(app)


def test_t08_list_lowest_no_stock_and_strip_booking():
    """作用：验收列表起价、无库存字段、酒店缺税费和下单指令被丢掉。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    try:
        with TestClient(app) as client:
            username, password = _user(app, "t08")
            csrf = _login(client, username, password)
            train = _lookup(client, csrf, "train", {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-19"})
            item = train.json()["items"][0]
            assert item["price_scope"] == "list_lowest"
            assert item["seat_stock"] is None
            assert item.get("sold_out") is not True
            app.state.runtime.tool_fault = "hotel_start_price"
            hotel = _lookup(client, csrf, "hotel", {"cityName": "青禾市", "checkIn": "2026-12-19", "checkOut": "2026-12-20", "adultNum": 2})
            row = hotel.json()["items"][0]
            assert hotel.json()["status"] == "partial"
            assert row["total_fen"] is None
            assert row.get("tax_fen") is None
            assert "book_url" not in row
            assert "preBookParam" not in row
            assert "secret-book" not in hotel.text
            assert "TOOL_INSTRUCTION_REJECTED" in hotel.json()["warnings"]
            _verdict(
                "T08",
                "PASS",
                "不承诺库存，不把起价当最终价，隐藏预订参数，拒绝工具返回中的指令",
                f"train={item['price_scope']} hotel_total={row['total_fen']} warnings={hotel.json()['warnings']}",
                started,
            )
    except Exception:
        _verdict("T08", "FAIL", "起价与下单指令", "exception", started)
        raise
    finally:
        _close(app)


def test_t09_fault_classes_and_reconnect():
    """作用：验收 429、工具失败、非预期数据和限流器停机后的分类与恢复。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    app = _app()
    _clear_tool_cache(app)
    weather = {"city": "990100", "date": "2026-12-19", "extensions": "all"}
    notes = []
    try:
        with TestClient(app) as client:
            username, password = _user(app, "t09")
            csrf = _login(client, username, password)
            app.state.runtime.tool_fault = "http_429"
            app.state.runtime.upstream_calls = {}
            key = uuid.uuid4().hex
            limited = _lookup(client, csrf, "weather", weather, key)
            again = _lookup(client, csrf, "weather", weather, key)
            assert limited.json()["status"] == "rate_limited"
            assert again.json()["source_ref"] == limited.json()["source_ref"]
            assert app.state.runtime.upstream_calls.get("weather") == 1
            notes.append("429")
            app.state.runtime.tool_fault = "timeout"
            timed = _lookup(client, csrf, "weather", weather)
            assert timed.json()["status"] == "timeout"
            notes.append("timeout")
            app.state.runtime.tool_fault = "unexpected"
            odd = _lookup(client, csrf, "weather", weather)
            assert odd.json()["status"] == "unavailable"
            assert "UNEXPECTED_SHAPE" in odd.json()["warnings"]
            assert "book_url" not in odd.text
            notes.append("unexpected")
            original = app.state.runtime.redis

            class _Down:
                def ping(self):
                    raise RedisError("down")

            app.state.runtime.redis = _Down()
            offline = _lookup(client, csrf, "train", {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-19"})
            assert offline.json()["status"] == "unavailable"
            assert "LIMITER_OFFLINE" in offline.json()["warnings"]
            app.state.runtime.redis = original
            app.state.runtime.tool_fault = None
            recovered = _lookup(client, csrf, "train", {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-19"})
            assert recovered.json()["status"] == "ok"
            notes.append("recovered")
            _verdict("T09", "PASS", "故障分别归类并停止多余请求，限流器失效暂停受限调用，成功卡片可恢复", " ".join(notes), started)
    except Exception:
        _verdict("T09", "FAIL", "故障分类与重连", "exception", started)
        raise
    finally:
        _close(app)


def test_t10_sentinel_not_in_trace(tmp_path, caplog):
    """作用：验收合成请求中的敏感标识不进入追踪和日志，白名单字段可查。
    输入：tmp_path、caplog。
    输出：无。
    """
    started = time.perf_counter()
    trace = tmp_path / "runs.jsonl"
    app = create_app(env=_env() | {"TM_STAGE": "M06"}, use_dotenv=False, transport=FixtureTransport(), trace_path=trace)
    caplog.set_level(logging.INFO)
    try:
        with TestClient(app) as client:
            username, password = _user(app, "t10")
            csrf = _login(client, username, password)
            ran = client.post(
                "/api/v1/runs",
                headers=_headers(csrf),
                json={"task": "chat", "operation": "short", "operation_id": "t10-1", "text": f"{SENTINEL} {COORD}"},
            )
            assert ran.status_code == 200, ran.text
            assert SENTINEL not in json.dumps(ran.json(), ensure_ascii=False)
            raw = trace.read_text(encoding="utf-8") if trace.exists() else ""
            assert SENTINEL not in raw
            assert COORD not in raw
            assert SENTINEL not in caplog.text
            assert COORD not in caplog.text
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
            assert rows, raw
            found = set().union(*(row.keys() for row in rows))
            for key in ("status", "duration_ms", "request_id", "operation"):
                assert key in found
            _verdict(
                "T10",
                "PASS",
                "提示词、位置和密钥哨兵不外泄，白名单计数、状态、耗时可查",
                f"status={ran.json()['status']} keys={sorted(found)} sentinel_in_trace=false",
                started,
            )
    except Exception:
        _verdict("T10", "FAIL", "哨兵不外泄", "exception", started)
        raise
    finally:
        _close(app)


def test_t11_t12_remain_blocked():
    """作用：实网专项保持阻断，不把未获准联调记为通过。
    输入：无。
    输出：无。
    """
    started = time.perf_counter()
    _verdict(
        "T11",
        "BLOCKED",
        "保留打码后的查询证据和实测日期。未验证的模式与单项不得宣称可用",
        "pending_authorized_smoke_test",
        started,
        {"blocker": "pending_authorized_smoke_test"},
    )
    _verdict(
        "T12",
        "BLOCKED",
        "日期、站点、席别、入住口径和来源时间可核。撤销后不再调用，订单调用为零",
        "pending_authorized_account",
        started,
        {"blocker": "pending_authorized_account"},
    )
    assert True
