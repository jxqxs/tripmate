"""M01：同一幂等请求只有一条旅行，账号隔离，环境隔离。"""
import json  # 验收结果写成 JSON
import os  # 复制环境并改阶段
import subprocess  # B01 只停启本项目的 Redis 容器
import threading  # A01 用两个线程同时提交同一键
import time  # 记录耗时，并在 Redis 重启后短暂等待
import uuid  # 每次用例使用新的用户名和旅行编号

from fastapi.testclient import TestClient  # 进程内访问会话和旅行接口
from sqlalchemy import text  # X01 用安全函数查出用户编号

from app.core.settings import ROOT  # 结果目录和私有文件都相对项目根
from app.main import create_app  # 按环境创建应用。M01 会连接数据库和 Redis
from app.services.accounts import provision_user  # 测试前直接建账号
from app.services.trips import create_trip, marker_key  # X01 在两个环境写入同一旅行编号

ARTIFACTS = ROOT / "var" / "test-artifacts" / "m01"  # A01、B01、X01 的结果目录


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float) -> None:
    """作用：把一条 M01 验收写成 JSON。
    输入：case_id、status、expected、actual 为结果字段；started 为起始时刻。
    输出：无。写入 var/test-artifacts/m01。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)  # 保留同目录里其他用例的文件
    payload = {
        "module": "M01",  # 登录和旅行
        "case_id": case_id,  # A01、B01 或 X01
        "profile": "fixture",  # 这三条都不访问模型
        "commit": "none",
        "config_digest": "m01",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "none",  # 不调用模型
        "status": status,
        "expected": expected,  # 通过标准的文字
        "actual": actual,  # 实际得到的旅行编号或摘要
        "trace_id": None,  # 没有模型追踪
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _env(environment: str = "fixture", **overrides: str) -> dict[str, str]:
    """作用：组装 M01 的进程环境。
    输入：environment 为数据环境，默认 fixture；overrides 为额外环境变量。
    输出：环境变量字典。
    """
    env = dict(os.environ)  # 复制。数据库地址来自当前进程，不在这里重写
    env["TM_STAGE"] = "M01"  # 打开会话和旅行，不打开模型入口
    env["TM_PROFILE"] = "fixture"  # 不访问外网
    env["TM_ENVIRONMENT"] = environment  # 行级安全按这个环境过滤
    env.update(overrides)  # 数据库宕机那条会换一个无效地址
    return env


def _login(client: TestClient, username: str, password: str) -> str:
    """作用：登录并取出 CSRF。
    输入：client 为测试客户端；username、password 为账号口令。
    输出：CSRF 原文。登录失败时断言失败。
    """
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})  # 会话接口
    assert response.status_code == 200, response.text  # 登录必须成功
    return response.json()["csrf_token"]  # 后面的写请求都要带这个值


def _app(environment: str = "fixture", **overrides: str):
    """作用：创建一个不读 .env 的 M01 应用。
    输入：environment 为数据环境；overrides 为额外环境变量。
    输出：FastAPI 应用。
    """
    return create_app(env=_env(environment, **overrides), use_dotenv=False)


def test_a01_idempotent_trip_survives_restart():
    """作用：确认并发同一幂等键只产生一条旅行，重启可读回，换正文则 409。
    输入：无。
    输出：无。通过后写入 A01 结果。
    """
    started = time.perf_counter()
    app = _app()  # 默认 fixture 环境
    password = "jia-pass"  # 这个用例专用口令
    username = f"jia-{uuid.uuid4().hex[:8]}"  # 避免和别的用例撞用户名
    provision_user(app.state.runtime.engine, username, password)  # 先建账号再登录
    key = uuid.uuid4().hex  # 两个线程共用这一把幂等键
    results: list[str] = []  # 两边返回的旅行编号

    def post() -> None:
        """作用：一个线程登录并提交同一份建旅行正文。
        输入：无。使用外层的应用、用户和幂等键。
        输出：无。把返回的旅行编号追加到结果列表。
        """
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 每个线程自己的会话
            response = client.post(
                "/api/v1/trips",  # 创建旅行
                headers={"Idempotency-Key": key, "X-CSRF-Token": csrf},  # 同一键
                json={"title": "空"},  # 同一正文
            )
            assert response.status_code == 200, response.text  # 两个线程都应成功，而不是一个 409
            results.append(response.json()["trip_id"])  # 收集编号，后面要求它们相同

    threads = [threading.Thread(target=post) for _ in range(2)]  # 同时两个请求
    for thread in threads:
        thread.start()  # 一起启动，让它们抢同一把幂等键
    for thread in threads:
        thread.join()  # 等两边都写完再比较
    assert len(set(results)) == 1  # 两个响应是同一条旅行
    trip_id = results[0]  # 后面重启仍要读到它
    restarted = _app()  # 新建应用，模拟进程重启。数据库里的旅行还在
    with TestClient(restarted) as client:
        csrf = _login(client, username, password)  # 重新登录
        listed = client.get("/api/v1/trips")  # 列表不需要 CSRF
        assert [item["trip_id"] for item in listed.json()["trips"]] == [trip_id]  # 只有刚才那一条
        mismatch = client.post(
            "/api/v1/trips",
            headers={"Idempotency-Key": key, "X-CSRF-Token": csrf},  # 键相同
            json={"title": "另一份正文"},  # 正文不同
        )
        assert mismatch.status_code == 409  # 不能用同一把键覆盖成另一条旅行
        assert mismatch.json()["error"]["code"] == "IDEMPOTENCY_MISMATCH"  # 错误码固定
        again = client.get("/api/v1/trips")  # 冲突之后再看列表
        assert len(again.json()["trips"]) == 1  # 没有多出第二条
    _verdict("A01", "PASS", "并发一次只产生一条旅行，重启可读回，异文 409", trip_id, started)


def test_b01_other_account_and_redis_loss():
    """作用：确认别的账号看不见旅行，Redis 停止后仍能读但不能新建。
    输入：无。
    输出：无。通过后写入 B01 结果。
    """
    started = time.perf_counter()
    app = _app()
    jia_name, yi_name = f"jia-{uuid.uuid4().hex[:8]}", f"yi-{uuid.uuid4().hex[:8]}"  # 两个互不相干的账号
    provision_user(app.state.runtime.engine, jia_name, "jia-pass")  # 甲
    provision_user(app.state.runtime.engine, yi_name, "yi-pass")  # 乙
    with TestClient(app) as jia:
        csrf = _login(jia, jia_name, "jia-pass")
        created = jia.post("/api/v1/trips", headers={"Idempotency-Key": "once", "X-CSRF-Token": csrf}, json={"title": "甲的旅行", "marker": "甲"})  # 甲创建
        trip_id = created.json()["trip_id"]  # 乙将用这个编号尝试读取
    with TestClient(app) as yi:
        _login(yi, yi_name, "yi-pass")  # 乙的会话
        assert yi.get(f"/api/v1/trips/{trip_id}").status_code == 404  # 详情当不存在
        assert yi.get(f"/api/v1/trips/{trip_id}/events").status_code == 404  # 事件同样不可见
        assert yi.get(f"/api/v1/trips/{trip_id}/file").status_code == 404  # 私有标记文件也不可见
    subprocess.run(["docker", "stop", "tripmate_redis"], check=True, capture_output=True)  # 只停本项目的 Redis，不碰别的容器
    try:
        with TestClient(app) as jia:
            csrf = _login(jia, jia_name, "jia-pass")  # 登录不依赖 Redis
            assert jia.get(f"/api/v1/trips/{trip_id}").json()["trip_id"] == trip_id  # 数据库仍能读出这条旅行
            replay = jia.post("/api/v1/trips", headers={"Idempotency-Key": "once", "X-CSRF-Token": csrf}, json={"title": "甲的旅行", "marker": "甲"})  # 同一键同一正文
            assert replay.json()["trip_id"] == trip_id  # 重放走数据库，不需要 Redis
            fresh = jia.post("/api/v1/trips", headers={"Idempotency-Key": "new", "X-CSRF-Token": csrf}, json={"title": "不该新建"})  # 新键
            assert fresh.status_code == 503  # 没有 Redis 时不能开始一次新的创建
        ready = TestClient(app).get("/health/ready")  # 数据库还在、Redis 不在
        assert ready.status_code == 200  # 就绪仍返回 200
        assert ready.json()["status"] == "degraded"  # 状态标明降级，而不是假装完全正常
    finally:
        subprocess.run(["docker", "start", "tripmate_redis"], check=True, capture_output=True)  # 无论断言是否通过都把 Redis 拉起来
        for _ in range(30):
            try:
                if app.state.runtime.redis.ping():
                    break  # 已经能响应，不用再等
            except Exception:
                time.sleep(0.3)  # 容器刚启动时连接会失败，短等后再试
    with TestClient(app) as jia:
        _login(jia, jia_name, "jia-pass")
        assert jia.get(f"/api/v1/trips/{trip_id}").json()["title"] == "甲的旅行"  # Redis 恢复后原旅行还在
    _verdict("B01", "PASS", "乙不可见；Redis 停止后仍能读且不能重复创建", trip_id, started)


def test_x01_environment_isolation():
    """作用：确认同一旅行编号在两个环境的库、缓存和文件互不可读。
    输入：无。
    输出：无。通过后写入 X01 结果。
    """
    started = time.perf_counter()
    fixture = _app("fixture")  # 第一套环境
    other = _app("alt")  # 第二套环境。用户表不分环境，所以同一个账号可以登录两边
    username = f"owner-{uuid.uuid4().hex[:8]}"
    provision_user(fixture.state.runtime.engine, username, "pass")  # 用户只建一次
    with fixture.state.runtime.engine.connect() as conn:
        owner_id = uuid.UUID(str(conn.execute(text("SELECT id FROM app.user_credentials(:username)"), {"username": username}).scalar_one()))  # 经安全函数取编号，测试角色不能直接读用户表
    trip_id = uuid.uuid4()  # 两个环境故意使用同一个旅行编号
    create_trip(
        fixture.state.runtime.engine, owner_id, "fixture", f"k-{trip_id}", {"title": "甲环境"},  # fixture 的标题
        fixture.state.runtime.private_dir, fixture.state.runtime.session_secret, fixture.state.runtime.redis, "fixture-mark", trip_id,  # 私有标记
    )
    create_trip(
        other.state.runtime.engine, owner_id, "alt", f"k-{trip_id}-alt", {"title": "乙环境"},  # alt 的标题。幂等键不同，避免和上一行冲突
        other.state.runtime.private_dir, other.state.runtime.session_secret, other.state.runtime.redis, "alt-mark", trip_id,
    )
    with TestClient(fixture) as client:
        _login(client, username, "pass")
        seen = client.get(f"/api/v1/trips/{trip_id}")  # fixture 应用
        assert seen.json()["title"] == "甲环境"  # 读到的是 fixture 那一行
        assert client.get(f"/api/v1/trips/{trip_id}/file").json()["marker"] == "fixture-mark"  # 私有文件也是这一套
    with TestClient(other) as client:
        _login(client, username, "pass")
        assert client.get(f"/api/v1/trips/{trip_id}").json()["title"] == "乙环境"  # 同一编号在 alt 里是另一标题
        assert client.get(f"/api/v1/trips/{trip_id}/file").json()["marker"] == "alt-mark"
    fixture_key = marker_key(fixture.state.runtime.session_secret, "fixture", owner_id, trip_id)  # 缓存键含环境
    alt_key = marker_key(other.state.runtime.session_secret, "alt", owner_id, trip_id)  # 环境不同，键必须不同
    assert fixture_key != alt_key  # 两套缓存不会互相覆盖
    assert fixture.state.runtime.redis.get(fixture_key) == "fixture-mark"  # fixture 键里是 fixture 标记
    assert other.state.runtime.redis.get(alt_key) == "alt-mark"  # alt 键里是 alt 标记
    assert (ROOT / "var" / "v5" / "private" / "alt" / str(owner_id) / f"{trip_id}.txt").read_text(encoding="utf-8") == "alt-mark"  # 文件按环境分子目录
    _verdict("X01", "PASS", "相同旅行 ID 在两个环境的库、缓存和文件互不可读", str(trip_id), started)


def test_database_down_is_not_ready():
    """作用：确认数据库不可达时就绪检查为 503，且不回显连接串。
    输入：无。
    输出：无。
    """
    app = _app(DATABASE_URL="postgresql://tripmate:invalid@127.0.0.1:1/tripmate")  # 端口 1 上没有数据库。口令是无效占位
    response = TestClient(app).get("/health/ready")  # 就绪会去探数据库
    assert response.status_code == 503  # 数据库不可用就不能报就绪
    assert "postgresql://" not in response.text  # 错误响应不回显连接串
