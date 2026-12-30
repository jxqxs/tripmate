"""M06 验收。

A06
要测试什么：
    天气、地点、周边、详情、步行、火车、酒店
    都能返回来源和查询时间。
    成功、空集合和字段缺失要分开。
输入什么：
    用固定合成参数逐项查询七类操作。
    再查七类各自的空集合。
    再查缺营业时间的详情，以及缺总时长的步行。
正确输出是什么：
    成功结果带 status、source_ref、observed_at。
    空集合 status 为 empty。
    详情缺营业时间、步行缺时长时 status 为 partial。
实际结果是什么：
    七类成功或部分结果都带 source_ref 和 observed_at。
    七类空集合 status 都是 empty。
    详情 open_hours 为空，status 为 partial。
    步行 duration_s 为空，status 为 partial。
    时间窗 remaining 2400、travel 1200、activity 600、buffer 900
    返回 conflict。
结论是什么：
    通过。
    七类查询都能返回来源和时间。
    空集合和字段缺失分开显示。

B06
要测试什么：
    401、429、超时、错误城市、酒店只回起价、
    Redis 停机、MCP 新增下单工具时，
    系统给出真实缺失状态。
输入什么：
    分别注入上述故障后再查询。
    同一幂等键重放一次 401 和 429。
正确输出是什么：
    未授权或限流不重复调用上游。
    名单外下单工具被阻断。
    缺库存不写成售罄。
    酒店起价的总价为空。
实际结果是什么：
    401 返回 not_connected，同一幂等键重放后 weather 仍只调用 1 次。
    429 返回 rate_limited，重放后仍只调用 1 次。
    超时返回 timeout。
    错误城市返回 unavailable。
    酒店只回起价时 status 为 partial，total_fen 为空。
    火车 seat_stock 为空，没有写成售罄。
    Redis 停机后火车返回 unavailable，warnings 含 LIMITER_OFFLINE。
    createOrder 返回 403。
    复核清单阻断 createOrder，weather 仍放行。
结论是什么：
    通过。
    未授权和限流没有重复调用上游。
    下单工具被阻断。
    缺失库存没有写成售罄。

X06
要测试什么：
    并发查询同一地点、同一目标日的天气时，
    上游只访问一次，两个消费者得到同一来源。
输入什么：
    两个线程同时查青禾市 2026-12-19 的天气。
    然后再换日期，并让缓存过期后重查。
正确输出是什么：
    空缓存时适配器调用次数为 1。
    两次结果的 source_ref 相同。
    换日期或过期后调用次数增加。
实际结果是什么：
    两路并发结果的 source_ref 相同。
    空缓存时 weather 适配器调用次数为 1。
    改查 2026-12-20 后调用次数变为 2。
    时钟拨过 5 分钟有效期后重查原日期，调用次数变为 3。
结论是什么：
    通过。
    同一地点同一目标日只访问一次上游。
    换日期或过期后会重新检查。
"""
import json  # 验收结果写成 JSON
import os  # 复制环境后把阶段设为 M06
import threading  # X06 并发查询
import time  # 记录耗时
import uuid  # 每次使用新的用户名
from datetime import datetime, timedelta  # X06 拨快时钟，让缓存过期
from zoneinfo import ZoneInfo  # 业务时间按上海时区

from fastapi.testclient import TestClient  # 登录和查询都走应用接口
from redis.exceptions import RedisError  # B06 模拟 Redis 停机

from app.core.settings import ROOT  # 验收结果目录相对项目根
from app.main import create_app  # M06 会打开工具接口
from app.services.accounts import provision_user  # 用例开始前建立账号

ARTIFACTS = ROOT / "var" / "test-artifacts" / "m06"  # A06、B06、X06 的结果目录


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float) -> None:
    """作用：把一条 M06 验收写成 JSON。
    输入：case_id、status、expected、actual 为结果；started 为起始时刻。
    输出：无。写入 var/test-artifacts/m06。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)  # 保留同目录里其他结果
    payload = {
        "module": "M06",  # 旅行工具
        "case_id": case_id,  # A06、B06 或 X06
        "profile": "fixture",  # 不访问高德和途牛
        "commit": "none",
        "config_digest": "m06",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "none",  # 查询结果来自固定适配器
        "status": status,
        "expected": expected,  # 通过标准
        "actual": actual,  # 实际看到的状态
        "trace_id": None,  # 这三条以工具结果为准
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    # 覆盖同名结果
    (ARTIFACTS / f"{case_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _env() -> dict[str, str]:
    """作用：组装 M06 fixture 环境。
    输入：无。
    输出：环境变量字典。
    """
    env = dict(os.environ)  # 数据库和 Redis 地址沿用当前进程
    env["TM_STAGE"] = "M06"  # 打开旅行工具
    env["TM_PROFILE"] = "fixture"  # 不访问外网
    env["TM_ENVIRONMENT"] = "fixture"  # 查询记在 fixture
    return env  # 交给 create_app


def _app():
    """作用：创建 M06 应用。
    输入：无。
    输出：FastAPI 应用。
    """
    return create_app(env=_env(), use_dotenv=False)  # 测试不读 .env


def _close(app) -> None:
    """作用：关闭检查点连接池和数据库引擎。
    输入：app 为刚创建的应用。
    输出：无。
    """
    app.state.runtime.pool.close()  # M06 启动时打开了检查点池
    app.state.runtime.engine.dispose()  # 释放数据库连接


def _login(client: TestClient, username: str, password: str) -> str:
    """作用：登录并取出 CSRF。
    输入：client 为测试客户端；username、password 为账号口令。
    输出：CSRF 原文。
    """
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})  # 会话接口
    assert response.status_code == 200, response.text  # 登录必须成功
    return response.json()["csrf_token"]  # 后续写请求都带这个值


def _headers(csrf: str) -> dict[str, str]:
    """作用：组成带 CSRF 和幂等键的请求头。
    输入：csrf 为登录令牌。
    输出：请求头字典。
    """
    return {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}  # 每次查询使用新键


def _clear_tool_cache(app) -> None:
    """作用：清掉上次留下的公共工具缓存，避免跨次运行互相命中。
    输入：app 为当前应用。
    输出：无。
    """
    prefix = f"tm:v5:{app.state.runtime.environment}:tool:"  # 只清本环境的工具键
    for key in app.state.runtime.redis.scan_iter(match=prefix + "*"):
        app.state.runtime.redis.delete(key)  # 逐个删除，不影响其他业务键


def _lookup(client: TestClient, csrf: str, operation: str, params: dict, key: str | None = None):
    """作用：提交一次规范查询。
    输入：client、csrf 为客户端和令牌；operation、params 为查询；key 可指定幂等键。
    输出：HTTP 响应。
    """
    headers = {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}  # 允许重放同一键
    return client.post("/api/v1/lookups", headers=headers, json={"operation": operation, "params": params})  # 查询入口


def test_a06_seven_lookups_return_source_and_time():
    """作用：确认七类查询都能返回来源和时间，并区分空结果和缺字段。
    输入：无。过程和期望见文件开头的 A06 说明。
    输出：无。通过后写入 A06 结果。

    要测试什么：
        七类操作逐项返回来源与查询时间。
        空集合和字段缺失分开。
    输入什么：
        固定合成参数查询七类操作。
        再查七类空集合、缺营业时间的详情，以及缺总时长的步行。
    正确输出是什么：
        成功结果带 source_ref 和 observed_at。
        空集合为 empty。
        缺营业时间和缺时长为 partial。
    实际结果是什么：
        七类都有 source_ref 和 observed_at。
        七类空集合都是 empty。
        详情 open_hours 为空，步行 duration_s 为空。
        时间窗返回 conflict。
    结论是什么：
        通过。
        七类查询返回来源和时间。
        空集合和字段缺失分开。
    """
    started = time.perf_counter()  # 开始计时
    app = _app()  # 打开 M06 应用
    username = f"m6a-{uuid.uuid4().hex[:8]}"  # 本条用例自己的账号
    password = "jia-pass"  # 测试口令
    provision_user(app.state.runtime.engine, username, password)  # 建立账号
    _clear_tool_cache(app)  # 先清上次留下的步行和天气缓存
    frozen = datetime(2026, 12, 18, 20, 0, tzinfo=ZoneInfo("Asia/Shanghai"))  # 固定观察时刻
    app.state.runtime.clock = lambda: frozen  # 先冻住，后面拨快才能让步行缓存过期
    cases = [
        ("weather", {"city": "990100", "date": "2026-12-19", "extensions": "all"}, "ok"),
        ("poi", {"keywords": "听雨桥", "region": "青禾市", "city_limit": True}, "ok"),
        ("nearby", {"place_ref": "place_a", "radius": 500, "keywords": "咖啡"}, "ok"),
        ("detail", {"id": "place_a"}, "partial"),
        ("walking", {"origin_ref": "place_a", "destination_ref": "station_b"}, "ok"),
        ("train", {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-19"}, "ok"),
        ("hotel", {"cityName": "青禾市", "checkIn": "2026-12-19", "checkOut": "2026-12-20", "adultNum": 2}, "ok"),
    ]  # 七类成功或可解释的部分结果
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            for operation, params, expected in cases:
                response = _lookup(client, csrf, operation, params)  # 逐项查询
                assert response.status_code == 200, response.text  # 查询必须成功返回
                body = response.json()  # 统一结果
                assert body["status"] == expected, response.text  # 状态符合这一项
                assert body["source_ref"], response.text  # 必须有来源
                assert body["observed_at"], response.text  # 必须有查询时间
                assert "fixture_data" in body["warnings"] or body["status"] == "partial", response.text  # 模拟数据带标记，或缺字段另标
            empties = [
                ("weather", {"city": "990100", "date": "2026-12-21", "extensions": "all"}),#天气    
                ("poi", {"keywords": "没有这家店", "region": "青禾市"}),#POI
                ("nearby", {"place_ref": "unknown", "radius": 500, "keywords": "咖啡"}),#附近
                ("detail", {"id": "missing_place"}),#详情
                ("walking", {"origin_ref": "place_a", "destination_ref": "cafe_c"}),#步行
                ("train", {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-21"}),#火车
                ("hotel", {"cityName": "青禾市", "adultNum": 2}),#酒店
            ]  # 七类各自的空集合
            for operation, params in empties:
                empty = _lookup(client, csrf, operation, params)  # 逐项查空结果
                assert empty.status_code == 200, empty.text  # 空集合仍返回统一结果
                assert empty.json()["status"] == "empty", empty.text  # 空集合不是失败
                assert empty.json()["source_ref"], empty.text  # 空结果也要有来源
                assert empty.json()["observed_at"], empty.text  # 空结果也要有查询时间
            missing = _lookup(client, csrf, "detail", {"id": "place_a"})  # 缺营业时间
            assert missing.json()["status"] == "partial", missing.text  # 缺字段标成部分结果
            assert missing.json()["items"][0]["open_hours"] is None, missing.text  # 营业时间保持未知
            later = frozen + timedelta(minutes=6)  # 超过刚才步行结果的有效期
            app.state.runtime.clock = lambda: later  # 拨快后必须重新查步行
            app.state.runtime.tool_fault = "missing_duration"  # 步行缺总时长
            walk = _lookup(client, csrf, "walking", {"origin_ref": "place_a", "destination_ref": "station_b"})  # 缺时长
            assert walk.json()["status"] == "partial", walk.text  # 不能从距离猜时长
            assert walk.json()["items"][0]["duration_s"] is None, walk.text  # 时长保持未知
            app.state.runtime.tool_fault = None  # 恢复固定成功响应
            window = client.post(
                "/api/v1/rules/window",
                headers=_headers(csrf),
                json={"remaining_s": 2400, "travel_s": 1200, "activity_s": 600, "buffer_s": 900},
            )  # 返程前时间窗
            assert window.json()["status"] == "conflict", window.text  # 10 分钟活动放不进 5 分钟窗口
        _verdict(
            "A06",
            "PASS",
            "七类查询返回来源和时间，空集合与缺字段分开",
            "七类均有来源和时间，七类空集合 empty，详情和步行缺字段 partial",
            started,
        )  # 写下通过结果
    finally:
        _close(app)  # 释放连接


def test_b06_faults_do_not_invent_inventory():
    """作用：确认故障时不重复调用，不放行下单工具，也不把缺失写成售罄。
    输入：无。过程和期望见文件开头的 B06 说明。
    输出：无。通过后写入 B06 结果。

    要测试什么：
        故障时展示缺失。
        不伪造票价或余票。
    输入什么：
        注入 401、429、超时、错误城市、酒店起价、Redis 停机和下单工具。
    正确输出是什么：
        未授权或限流重放不增加调用。
        下单工具被阻断。
        缺失不变成售罄。
    实际结果是什么：
        401 和 429 重放后都只调用上游 1 次。
        超时为 timeout，错误城市为 unavailable。
        酒店起价 total_fen 为空。
        火车库存为空，没有写成售罄。
        Redis 停机返回 LIMITER_OFFLINE。
        createOrder 被 403 阻断。
    结论是什么：
        通过。
        故障时展示真实缺失。
        没有伪造票价或余票。
    """
    started = time.perf_counter()  # 开始计时
    app = _app()  # 打开 M06 应用
    username = f"m6b-{uuid.uuid4().hex[:8]}"  # 本条用例自己的账号
    password = "jia-pass"  # 测试口令
    provision_user(app.state.runtime.engine, username, password)  # 建立账号
    _clear_tool_cache(app)  # 故障用例也从空缓存开始
    weather = {"city": "990100", "date": "2026-12-19", "extensions": "all"}  # 固定天气参数
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            app.state.runtime.tool_fault = "http_401"  # 模拟未授权
            first_key = uuid.uuid4().hex  # 同一幂等键
            denied = _lookup(client, csrf, "weather", weather, first_key)  # 第一次未授权
            replay = _lookup(client, csrf, "weather", weather, first_key)  # 重放
            assert denied.json()["status"] == "not_connected", denied.text  # 未授权
            assert replay.json()["source_ref"] == denied.json()["source_ref"], replay.text  # 重放同一来源
            assert app.state.runtime.upstream_calls.get("weather") == 1, app.state.runtime.upstream_calls  # 没有第二次上游调用
            app.state.runtime.tool_fault = "http_429"  # 模拟限流
            app.state.runtime.upstream_calls = {}  # 重新计数
            limit_key = uuid.uuid4().hex  # 限流幂等键
            limited = _lookup(client, csrf, "weather", weather, limit_key)  # 第一次限流
            again = _lookup(client, csrf, "weather", weather, limit_key)  # 重放
            assert limited.json()["status"] == "rate_limited", limited.text  # 限流
            assert again.json()["source_ref"] == limited.json()["source_ref"], again.text  # 重放同一来源
            assert app.state.runtime.upstream_calls.get("weather") == 1, app.state.runtime.upstream_calls  # 限流不重复调用
            app.state.runtime.tool_fault = "timeout"  # 模拟超时
            timed = _lookup(client, csrf, "weather", weather)  # 超时查询
            assert timed.json()["status"] == "timeout", timed.text  # 超时保持超时
            app.state.runtime.tool_fault = None  # 恢复正常固定响应
            wrong = _lookup(client, csrf, "weather", {"city": "临江市", "date": "2026-12-19"})  # 错误城市
            assert wrong.json()["status"] == "unavailable", wrong.text  # 不借用其他城市天气
            app.state.runtime.tool_fault = "hotel_start_price"  # 酒店只回起价
            hotel = _lookup(
                client,
                csrf,
                "hotel",
                {"cityName": "青禾市", "checkIn": "2026-12-19", "checkOut": "2026-12-20", "adultNum": 2},
            )  # 起价查询
            assert hotel.json()["status"] == "partial", hotel.text  # 口径未知
            assert hotel.json()["items"][0]["total_fen"] is None, hotel.text  # 总价为空，不写成 0
            app.state.runtime.tool_fault = None  # 恢复
            train = _lookup(
                client,
                csrf,
                "train",
                {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-19"},
            )  # 列表没有席别库存
            assert train.json()["items"][0]["seat_stock"] is None, train.text  # 库存未知
            assert train.json()["items"][0].get("sold_out") is not True, train.text  # 缺失不能写成售罄
            original_redis = app.state.runtime.redis  # 先留下可用客户端

            class _Down:
                """作用：模拟 Redis 停机。
                输入：无。
                输出：无。ping 失败。
                """
                def ping(self):
                    """作用：模拟探测失败。
                    输入：无。
                    输出：无。抛出 Redis 错误。
                    """
                    raise RedisError("down")  # 让 redis_ready 判定不可用

            app.state.runtime.redis = _Down()  # 停掉限流器
            offline = _lookup(
                client,
                csrf,
                "train",
                {"departureCityName": "青禾市", "arrivalCityName": "临江市", "departureDate": "2026-12-19"},
            )  # 受限查询
            assert offline.json()["status"] == "unavailable", offline.text  # 限流器失效
            assert "LIMITER_OFFLINE" in offline.json()["warnings"], offline.text  # 原因可核对
            app.state.runtime.redis = original_redis  # 恢复 Redis
            blocked = client.post(
                "/api/v1/lookups",
                headers=_headers(csrf),
                json={"operation": "createOrder", "params": {}},
            )  # 名单外下单操作
            assert blocked.status_code == 403, blocked.text  # 阻断
            review = client.post(
                "/api/v1/mcp/review",
                headers=_headers(csrf),
                json={"discovered": ["weather", "createOrder"]},
            )  # 远端新增下单工具
            assert "createOrder" in review.json()["blocked"], review.text  # 下单工具不放行
            assert "weather" in review.json()["allowed"], review.text  # 原有只读工具继续可用
        _verdict("B06", "PASS", "故障时不重复调用，不放行下单工具，缺失不变成售罄", "401/429 各调用一次，createOrder 被阻断，库存保持未知", started)  # 写下通过结果
    finally:
        _close(app)  # 释放连接


def test_x06_same_weather_hits_upstream_once():
    """作用：确认并发查询同一天气只访问一次上游，换条件或过期后重新检查。
    输入：无。过程和期望见文件开头的 X06 说明。
    输出：无。通过后写入 X06 结果。

    要测试什么：
        同一事实只取一次。
        换日期或过期后必须重查。
    输入什么：
        两路并发查询青禾市 2026-12-19 天气。
        再查 2026-12-20，并把时钟拨过有效期后重查。
    正确输出是什么：
        首次并发后调用次数为 1。
        两路 source_ref 相同。
        换日期或过期后再次调用。
    实际结果是什么：
        两路 source_ref 相同，首次并发调用 1 次。
        换日期后调用 2 次。
        过期后重查调用 3 次。
    结论是什么：
        通过。
        同一天气只访问一次上游。
        换日期或过期后重新检查。
    """
    started = time.perf_counter()  # 开始计时
    app = _app()  # 打开 M06 应用
    username = f"m6x-{uuid.uuid4().hex[:8]}"  # 本条用例自己的账号
    password = "jia-pass"  # 测试口令
    provision_user(app.state.runtime.engine, username, password)  # 建立账号
    _clear_tool_cache(app)  # 空缓存才能证明上游只访问一次
    params = {"city": "990100", "date": "2026-12-19", "extensions": "all"}  # 同一目标
    results: list[dict] = []  # 两路结果
    errors: list[str] = []  # 线程里的失败
    frozen = datetime(2026, 12, 18, 20, 0, tzinfo=ZoneInfo("Asia/Shanghai"))  # 固定观察时刻
    app.state.runtime.clock = lambda: frozen  # 先冻住时间，方便后面拨快过期

    def _one():
        """作用：用独立客户端发起一次相同天气查询。
        输入：无。使用外层账号。
        输出：无。结果放进 results。
        """
        try:
            with TestClient(app) as client:
                csrf = _login(client, username, password)  # 每路自己登录
                response = _lookup(client, csrf, "weather", params)  # 同一查询
                if response.status_code != 200:
                    errors.append(response.text)  # 记下失败正文
                    return
                results.append(response.json())  # 保存成功结果
        except Exception as exc:
            errors.append(type(exc).__name__)  # 只记异常类型

    try:
        app.state.runtime.upstream_calls = {}  # 从零计数
        workers = [threading.Thread(target=_one), threading.Thread(target=_one)]  # 两路并发
        for worker in workers:
            worker.start()  # 同时出发
        for worker in workers:
            worker.join()  # 等两路结束
        assert not errors, errors  # 两路都要成功
        assert len(results) == 2, results  # 两个消费者都有结果
        assert results[0]["source_ref"] == results[1]["source_ref"], results  # 同一来源
        assert app.state.runtime.upstream_calls.get("weather") == 1, app.state.runtime.upstream_calls  # 上游恰好一次
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 再登录做后续查询
            other = _lookup(client, csrf, "weather", {"city": "990100", "date": "2026-12-20", "extensions": "all"})  # 换日期
            assert other.status_code == 200, other.text  # 新日期可查
            assert app.state.runtime.upstream_calls.get("weather") == 2, app.state.runtime.upstream_calls  # 换条件后重查
            later = frozen + timedelta(minutes=6)  # 超过固定结果的 5 分钟有效期
            app.state.runtime.clock = lambda: later  # 拨快业务时钟
            expired = _lookup(client, csrf, "weather", params)  # 过期后重查原日期
            assert expired.status_code == 200, expired.text  # 重查成功
            assert app.state.runtime.upstream_calls.get("weather") == 3, app.state.runtime.upstream_calls  # 过期后必须重新检查
        _verdict("X06", "PASS", "并发同一天气只访问一次上游，换日期或过期后重查", "并发调用 1 次且来源相同，换日期和过期后继续增加", started)  # 写下通过结果
    finally:
        _close(app)  # 释放连接
