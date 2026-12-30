"""M02：fixture 记账、失败注入和并发额度。"""
import json  # 解析追踪文件，并写验收结果
import logging  # B02 把日志级别放到 INFO，才能检查有没有打出哨兵
import math  # 向量必须有限，并且范数大于 0
import os  # 复制环境并固定在 M02 fixture
import threading  # X02 两个线程同时抢最后一次额度
import time  # 记录耗时，并给并发屏障一个等待上限
import uuid  # 用户名和根任务编号

from fastapi.testclient import TestClient  # 登录后调用 /runs
from sqlalchemy import text  # 读账本，并在 X02 里预先插入只剩 1 次的额度

from app.ai.transport import FixtureTransport, Outcome, ScriptedTransport  # 固定回复和按队列注入的失败
from app.core import net  # 读取外部请求计数，确认 fixture 没有放行
from app.core.settings import ROOT  # 验收文件目录
from app.main import create_app  # M02 打开模型入口，不打开 M03 的连接池
from app.services.accounts import provision_user  # 用例开始前建账号
from app.services.trips import bind_user  # 读账本和插额度前设置行级安全

ARTIFACTS = ROOT / "var" / "test-artifacts" / "m02"  # A02、B02、X02 的结果目录
SENTINEL = "sk-sentinel-m02"  # 放进提示词。它不能出现在回答、追踪或日志里
COORD = "31.2301,121.4737"  # 坐标哨兵，同样不能落盘


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float, model: str = "qwen-flash", trace_id: str | None = None) -> None:
    """作用：把一条 M02 夹具验收写成 JSON。
    输入：case_id、status、expected、actual 为结果；started 为起始时刻；model 默认短对话模型；trace_id 可空。
    输出：无。写入 var/test-artifacts/m02。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    payload = {
        "module": "M02",
        "case_id": case_id,
        "profile": "fixture",  # 这三条都不访问千问
        "commit": "none",
        "config_digest": "m02",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": model,  # 默认短对话模型名
        "status": status,
        "expected": expected,
        "actual": actual,
        "trace_id": trace_id,  # A02 记下短对话的 request_id
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _env(**overrides: str) -> dict[str, str]:
    """作用：组装 M02 fixture 环境。
    输入：overrides 可把 Redis 地址换成不可达。
    输出：环境变量字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M02"  # 打开 /runs，不打开对话接口
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    env.update(overrides)
    return env


def _login(client: TestClient, username: str, password: str) -> str:
    """作用：登录并取出 CSRF。
    输入：client 为测试客户端；username、password 为账号口令。
    输出：CSRF 原文。
    """
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _app(transport=None, trace: str | None = None, **overrides: str):
    """作用：创建一个 M02 应用。不传传输时用默认夹具。
    输入：transport 可替换；trace 为追踪文件，可空；overrides 为额外环境变量。
    输出：FastAPI 应用。
    """
    return create_app(env=_env(**overrides), use_dotenv=False, transport=transport, trace_path=None if trace is None else trace)


def _post(client: TestClient, csrf: str, payload: dict):
    """作用：提交一次模型调用。
    输入：client 为测试客户端；csrf 为令牌；payload 为任务、操作和文本。
    输出：HTTP 响应。
    """
    return client.post("/api/v1/runs", headers={"X-CSRF-Token": csrf}, json=payload)


def _cost(engine, owner, operation_id: str):
    """作用：按尝试号读出这个操作的账本行。
    输入：engine 为数据库；owner 为用户编号；operation_id 为操作号。
    输出：账本行列表。成本应为空。
    """
    with engine.begin() as conn:
        bind_user(conn, owner, "fixture")  # 只能看见这个用户的账本
        return conn.execute(
            text(
                """
                SELECT cost_cny, input_tokens, count(*) OVER () AS total
                FROM app.usage_ledger
                WHERE operation_id = :operation_id
                ORDER BY attempt_no
                """
            ),  # total 是这个操作号的行数，重试后应是 2
            {"operation_id": operation_id},
        ).mappings().all()


def test_a02_fixture_gateway_records_root_and_attempt(tmp_path):
    """作用：确认五个端口走夹具时成本为空、追踪成对，且没有外部请求。
    输入：tmp_path 为追踪文件目录。
    输出：无。通过后写入 A02 结果。
    """
    started = time.perf_counter()
    before = net.external_requests  # 用例开始前的放行次数
    transport = FixtureTransport()  # 固定回复、固定向量和固定背景
    app = _app(transport, str(tmp_path / "runs.jsonl"))  # 追踪写到临时文件
    username = f"m2a-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    owner = provision_user(app.state.runtime.engine, username, password)  # 读账本要用这个编号
    trace_id = None  # 短对话的 request_id
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            denied = _post(client, csrf, {"task": "chat", "operation": "vision", "operation_id": "vis-0", "text": "看看", "consent": False})  # 没授权的看图
            assert denied.status_code == 403  # 授权不足，不扣额度
            assert transport.calls == 0  # 没有进入传输层
            prompt = f"请只回复收到。{SENTINEL} {COORD}"  # 原话里同时放密钥前缀哨兵和坐标
            short = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "short-1", "text": prompt, "allowed_ids": ["place-1"]})
            assert short.status_code == 200, short.text
            body = short.json()
            trace_id = body["request_id"]  # 后面用它在追踪文件里找出这一对记录
            assert body["status"] == "ok"  # 夹具短对话成功
            assert body["cost_cny"] is None  # 价格表为空，成本不是 0
            assert body["output"] == {"action": "reply", "text": "我在。", "refs": []}  # 固定的三字段回复
            assert SENTINEL not in body["output"]["text"]  # 回答不回显哨兵
            assert body["model"] == "qwen-flash"  # 短对话模型名来自配置
            seen = _cost(app.state.runtime.engine, owner, "short-1")
            assert seen[0]["cost_cny"] is None  # 账本里的成本也是空
            assert seen[0]["input_tokens"] == 12  # 夹具给短对话记的输入用量
            vision = _post(
                client, csrf,
                {"task": "chat", "operation": "vision", "operation_id": "vis-1", "text": "水面", "consent": True, "allowed_ids": ["photo-1"]},  # 这次授权为真
            )
            assert vision.status_code == 200
            assert vision.json()["output"]["text"] == "画面里有水面。"  # 看图夹具的固定描述
            embed = _post(client, csrf, {"task": "chat", "operation": "embed", "operation_id": "emb-1", "texts": [f"样本水面{index:02d}" for index in range(9)]})  # 9 条，按 8 一批应发送两次
            assert embed.status_code == 200, embed.text
            vectors = embed.json()["output"]["vectors"]
            assert len(vectors) == 9  # 九条文本九条向量
            assert len(vectors[0]) == 1024  # 维数与配置一致
            assert all(math.isfinite(item) and item != 0 for item in vectors[0])  # 每个分量有限且非零
            assert math.fsum(item * item for item in vectors[0]) > 0  # 整条不是零向量
            assert embed.json()["cost_cny"] is None  # 向量同样不计成 0 元
            art = _post(client, csrf, {"task": "journal", "operation": "art", "operation_id": "art-1", "text": "浅色纸纹"})  # 手账任务允许生图
            assert art.json()["status"] == "ok"
            assert art.json()["output"]["asset"] == "fixture-background"  # 夹具背景名
            app.state.runtime.profile = "live"  # 临时改成 live，只为走「生图开关关闭」那条分支
            blocked = _post(client, csrf, {"task": "journal", "operation": "art", "operation_id": "art-live", "text": "浅色纸纹"})
            app.state.runtime.profile = "fixture"  # 立刻改回，后面的计数仍按夹具解释
            assert blocked.json()["status"] == "template"  # 没有真正生图
            assert blocked.json()["output"]["asset"] == "paper-template"  # 固定纸张模板
        assert transport.calls == 5  # 短对话、看图、向量两批、夹具生图。模板那次不计入
        assert net.external_requests == before  # 全程没有放行外网
        raw = (tmp_path / "runs.jsonl").read_text(encoding="utf-8")
        assert SENTINEL not in raw  # 追踪里没有密钥哨兵
        assert COORD not in raw  # 追踪里没有坐标
        assert "postgresql://" not in raw  # 追踪里没有连接串
        mine = [json.loads(line) for line in raw.splitlines() if f'"request_id": "{trace_id}"' in line or json.loads(line)["request_id"] == trace_id]  # 短对话的根记录和子记录
        assert [item["attempt_no"] for item in mine] == [0, 1]  # 0 是路由，1 是第一次模型尝试
        assert mine[0]["operation"] == "route"  # 根记录
        assert mine[1]["operation"] == "short"  # 子记录是短对话
        assert mine[1]["module"] == "M02"
        assert mine[1]["prompt_version"] == "tm-5.0.0"
        assert mine[1]["ls_model_name"] == "qwen-flash"
        assert mine[1]["profile"] == "fixture"  # 即使中途改过 live，这条记录仍是夹具
    finally:
        app.state.runtime.engine.dispose()  # 释放连接
    _verdict("A02", "PASS", "fixture 记下根链路和模型尝试，成本为空，外部请求为零", trace_id or "", started, trace_id=trace_id)


def test_b02_failures_do_not_leak_or_over_retry(tmp_path, caplog):
    """作用：确认可重试失败只再发一次，其余失败不重发，追踪失败仍返回答案。
    输入：tmp_path 为追踪目录；caplog 用来检查日志不含哨兵。
    输出：无。通过后写入 B02 结果。
    """
    started = time.perf_counter()
    caplog.set_level(logging.INFO)  # 网关用 INFO 打状态。下面要确认日志里没有哨兵
    before = net.external_requests
    reply = Outcome("ok", {"action": "reply", "text": "我在。", "refs": []}, input_tokens=2, output_tokens=1)  # 重试成功时弹出的那条
    cases = {
        "timeout": ScriptedTransport([Outcome("not_sent", retryable=True), reply]),  # 第一次没发出去，第二次成功
        "limited": ScriptedTransport([Outcome("rate_limited", retryable=True), reply]),  # 429 后再成功
        "auth": ScriptedTransport([Outcome("unauthorized"), reply]),  # 第二条不该被取出
        "unknown_bill": ScriptedTransport([Outcome("ambiguous"), reply]),  # 读超时，不能再发
        "partial": ScriptedTransport([Outcome("partial", {"text": "已经写到这里"}), reply]),  # 已有可见文字
        "extra": ScriptedTransport([Outcome("ok", {"action": "reply", "text": "我在。", "refs": [], "extra": 1}), reply]),  # 多了一个字段
        "book": ScriptedTransport([Outcome("ok", {"action": "book", "text": "订", "refs": []}), reply]),  # 动作不在允许集合
        "ref": ScriptedTransport([Outcome("ok", {"action": "reply", "text": "我在。", "refs": ["nope"]}), reply]),  # 引用不在允许编号里
    }
    app = _app(cases["timeout"], str(tmp_path / "runs.jsonl"))  # 先装超时这条队列
    username = f"m2b-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    owner = provision_user(app.state.runtime.engine, username, password)
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            timeout = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "to-1", "text": "超时"})
            assert timeout.json()["status"] == "ok"  # 重试后成功
            assert cases["timeout"].calls == 2  # 第一次失败加一次重试
            assert app.state.runtime.pauses  # 记录过退避。夹具不真的睡眠
            assert len(_cost(app.state.runtime.engine, owner, "to-1")) == 2  # 账本有两次尝试
            app.state.runtime.transport = cases["limited"]  # 换成 429 队列
            limited = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "rl-1", "text": "限额"})
            assert limited.json()["status"] == "ok"
            assert cases["limited"].calls == 2  # 限流也只再试一次
            app.state.runtime.transport = cases["auth"]
            auth = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "au-1", "text": "凭证"})
            assert auth.json()["status"] == "unauthorized"  # 凭证错误不重试
            assert cases["auth"].calls == 1
            assert len(cases["auth"].outcomes) == 1  # 预备的成功回复还在队列里，说明没被发出
            app.state.runtime.transport = cases["unknown_bill"]
            unknown = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "bu-1", "text": "不明"})
            assert unknown.json()["status"] == "billing_unknown"  # 不能判断是否扣费
            assert cases["unknown_bill"].calls == 1  # 不自动再发
            app.state.runtime.transport = cases["partial"]
            partial = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "pa-1", "text": "中断"})
            assert partial.json()["status"] == "interrupted"  # 半截结果标记中断
            assert partial.json()["output"]["text"] == "已经写到这里"  # 可见文字原样返回，供调用方决定
            assert cases["partial"].calls == 1
            app.state.runtime.transport = cases["extra"]
            extra = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "ex-1", "text": "多字段"})
            assert extra.json()["status"] == "invalid_output"  # 多出的字段使整份输出无效
            assert cases["extra"].calls == 1
            app.state.runtime.transport = cases["book"]
            book = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "bk-1", "text": "越权", "allowed_ids": ["place-1"]})
            assert book.json()["status"] == "invalid_output"  # book 不是允许的动作
            assert cases["book"].calls == 1
            app.state.runtime.transport = cases["ref"]
            ref = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "rf-1", "text": "错号", "allowed_ids": ["place-1"]})
            assert ref.json()["status"] == "invalid_output"  # 引用了没给过的编号
            assert cases["ref"].calls == 1

            def boom(_events):
                """作用：让追踪导出故意失败。
                输入：_events 为待导出记录，此处忽略。
                输出：无。总会抛出 RuntimeError。
                """
                raise RuntimeError("export")  # 追踪导出故意失败。回答仍要返回

            app.state.runtime.exporter = boom
            app.state.runtime.transport = ScriptedTransport([reply])  # 这一次模型本身是成功的
            leaked = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "tr-1", "text": f"{SENTINEL} {COORD}"})
            assert leaked.status_code == 200  # 导出失败不把请求变成 500
            assert leaked.json()["status"] == "ok"  # 回答状态仍是成功
            assert leaked.json()["output"]["text"] == "我在。"
            assert leaked.json()["error_code"] == "trace_export_failed"  # 错误码标明追踪没写出去
            raw = (tmp_path / "runs.jsonl").read_text(encoding="utf-8")
            assert SENTINEL not in raw  # 拒绝写入后，文件里没有哨兵
            assert COORD not in raw
            assert SENTINEL not in caplog.text  # 日志只有状态码
            assert COORD not in caplog.text
            assert "postgresql://" not in caplog.text
        seed = _app()  # 另一个应用，先在 Redis 正常时登记一次操作
        try:
            with TestClient(seed) as client:
                csrf = _login(client, username, password)
                made = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "seed-op", "text": "已登记"})
                assert made.json()["status"] == "ok"  # 这条会留在数据库里
            offline = _app(**{"REDIS_URL": "redis://:invalid@127.0.0.1:1/0"})  # 新应用连不上 Redis。口令是无效占位
            try:
                with TestClient(offline) as client:
                    csrf = _login(client, username, password)
                    replay = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "seed-op", "text": "已登记"})  # 同一操作号
                    assert replay.status_code == 200
                    assert replay.json()["status"] == "ok"  # 终态重放不需要 Redis
                    assert offline.state.runtime.transport.calls == 0  # 重放没有发送
                    fresh = _post(client, csrf, {"task": "chat", "operation": "short", "operation_id": "new-op", "text": "新的"})  # 新操作号
                    assert fresh.status_code == 503
                    assert fresh.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"  # 没有 Redis 不能开始新的扣费
                    assert offline.state.runtime.transport.calls == 0  # 新请求也没发送
            finally:
                offline.state.runtime.engine.dispose()
        finally:
            seed.state.runtime.engine.dispose()
        assert net.external_requests == before  # 失败注入全程没有外网
    finally:
        app.state.runtime.engine.dispose()
    _verdict("B02", "PASS", "可重试一次，授权和不明扣费不重发，追踪失败仍返回答案且不含哨兵", "classified", started)


def test_x02_one_remaining_slot_admits_one_request(tmp_path):
    """作用：确认只剩一次额度时，并发请求里只有一条进入传输。
    输入：tmp_path 为追踪目录。
    输出：无。通过后写入 X02 结果。
    """
    started = time.perf_counter()
    before = net.external_requests
    transport = ScriptedTransport([Outcome("ok", {"action": "reply", "text": "我在。", "refs": []}) for _ in range(4)])  # 预备四次成功。实际只应消耗一次
    app = _app(transport, str(tmp_path / "runs.jsonl"))
    username = f"m2x-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    owner = provision_user(app.state.runtime.engine, username, password)
    root = uuid.uuid4()  # 两个请求共用这个根任务
    with app.state.runtime.engine.begin() as conn:
        bind_user(conn, owner, "fixture")
        conn.execute(
            text(
                """
                INSERT INTO app.run_budgets (
                  environment, root_run_id, owner_id, task, text_limit, tool_limit, embed_limit, art_limit
                ) VALUES ('fixture', :root, :owner, 'chat', 1, 0, 0, 0)
                """
            ),  # 文本上限预置成 1，已用是 0。工具、向量、生图都是 0
            {"root": root, "owner": owner},
        )
    results: list[tuple[str, dict]] = []  # (操作号, 响应)
    barrier = threading.Barrier(2)  # 两个线程都登录完再一起提交，避免一个先跑完

    def worker(operation_id: str) -> None:
        """作用：登录后与同伴同时提交共用根任务的短对话。
        输入：operation_id 为这个线程自己的操作号。
        输出：无。把响应追加到结果列表。
        """
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            barrier.wait(timeout=5)  # 两边都到了才继续。5 秒不到就失败
            response = _post(
                client, csrf,
                {"task": "chat", "operation": "short", "operation_id": operation_id, "text": "同时", "root_run_id": str(root)},
            )
            assert response.status_code == 200, response.text  # 额度不够是 200 降级，不是 500
            results.append((operation_id, response.json()))

    threads = [threading.Thread(target=worker, args=(f"slot-{index}",)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()  # 两边都返回后再看状态
    statuses = sorted(item["status"] for _name, item in results)  # 排序后便于固定比较
    try:
        assert statuses == ["degraded", "ok"]  # 恰好一个成功，一个因为额度降级
        assert transport.calls == 1  # 只有成功的那条进入传输
        winner = next(name for name, item in results if item["status"] == "ok")  # 成功那次的操作号
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            replay = _post(
                client, csrf,
                {"task": "chat", "operation": "short", "operation_id": winner, "text": "重放", "root_run_id": str(root)},  # 同一操作号
            )
            assert replay.status_code == 200
            assert replay.json()["status"] == "ok"  # 终态重放仍是成功
            changed = _post(
                client, csrf,
                {"task": "planning", "operation": "short", "operation_id": "after-task", "text": "换任务", "root_run_id": str(root)},  # 换了任务名，根任务额度仍是原来那一行
            )
            assert changed.json()["status"] == "degraded"  # 文本额度已经用掉，不能再发送
        assert transport.calls == 1  # 重放和换任务都没有再发送
        assert net.external_requests == before
    finally:
        app.state.runtime.engine.dispose()
    _verdict("X02", "PASS", "只剩一次额度时只有一条进入传输层，另一条降级，重放不再发送", " ".join(statuses), started)
