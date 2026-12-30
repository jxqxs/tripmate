"""M07 验收。

A07
要测试什么：
    青禾市样例里，公园已到访、次日返程锁定。
    取消未付款旧塔后，确认前费用不变，确认后只新增一个版本。
输入什么：
    写入第 1 版计划，已知费用 102000 分。
    提案取消 old_tower。
    先读计划，再 accept。
正确输出是什么：
    确认前 revision 1、known_fen 102000。
    确认后 revision 2、known_fen 94000、remaining_fen 26000。
    返程车站仍锁定。只产生一个新版本。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m07/A07.json。
结论是什么：
    以实际断言为准。

B07
要测试什么：
    与返程冲突的活动、去掉酒店价格、两端同时确认、拒绝提案、已付门票。
输入什么：
    分别提交冲突候选、缺价候选、两个 accept、一次 reject，以及先记账再取消旧塔。
正确输出是什么：
    冲突和缺价不改版本。
    同时确认只有一次升到版本 2，另一次 409 或 412。
    拒绝后仍是 102000。
    门票已付且退款未知时，取消旧塔后仍保留 102000。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m07/B07.json。
结论是什么：
    以实际断言为准。

X07
要测试什么：
    最后一站放在返程前 5 分钟且回站要 20 分钟，或候选要求未同意消费。
输入什么：
    remaining_to_return_s=300，return_travel_s=1200，activity_s=60。
    再提交 extra_cost_fen=2000。
正确输出是什么：
    校验器拒绝，计划仍是版本 1、102000 分。
实际结果是什么：
    由本文件运行后写入 var/test-artifacts/m07/X07.json。
结论是什么：
    以实际断言为准。
"""
import json  # 验收结果写成 JSON
import os  # 复制环境后把阶段设为 M07
import threading  # B07 两端同时确认
import time  # 记录耗时
import uuid  # 每次使用新的用户名

from fastapi.testclient import TestClient  # 登录和规划都走应用接口

from app.core.settings import ROOT  # 验收结果目录相对项目根
from app.main import create_app  # M07 会打开提案接口
from app.services.accounts import provision_user  # 用例开始前建立账号

ARTIFACTS = ROOT / "var" / "test-artifacts" / "m07"  # A07、B07、X07 的结果目录


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float) -> None:
    """作用：把一条 M07 验收写成 JSON。
    输入：case_id、status、expected、actual 为结果；started 为起始时刻。
    输出：无。写入 var/test-artifacts/m07。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)  # 保留同目录里其他结果
    payload = {
        "module": "M07",  # 行程规划
        "case_id": case_id,  # A07、B07 或 X07
        "profile": "fixture",  # 使用青禾市固定样例
        "commit": "none",
        "config_digest": "m07",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "none",  # 不调用规划模型
        "status": status,
        "expected": expected,  # 通过标准
        "actual": actual,  # 实际看到的状态
        "trace_id": None,  # 这三条以接口结果为准
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")  # 覆盖同名结果


def _env() -> dict[str, str]:
    """作用：组装 M07 fixture 环境。
    输入：无。
    输出：环境变量字典。
    """
    env = dict(os.environ)  # 数据库和 Redis 地址沿用当前进程
    env["TM_STAGE"] = "M07"  # 打开行程规划
    env["TM_PROFILE"] = "fixture"  # 不访问外网
    env["TM_ENVIRONMENT"] = "fixture"  # 计划记在 fixture
    return env  # 交给 create_app


def _app():
    """作用：创建 M07 应用。
    输入：无。
    输出：FastAPI 应用。
    """
    return create_app(env=_env(), use_dotenv=False)  # 测试不读 .env


def _close(app) -> None:
    """作用：关闭检查点连接池和数据库引擎。
    输入：app 为刚创建的应用。
    输出：无。
    """
    app.state.runtime.pool.close()  # M07 仍会打开 M03 检查点池
    app.state.runtime.engine.dispose()  # 释放数据库连接


def _login(client: TestClient, username: str, password: str) -> str:
    """作用：登录并取出 CSRF。
    输入：client、username、password。
    输出：CSRF 原文。
    """
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})  # 会话接口
    assert response.status_code == 200, response.text  # 登录必须成功
    return response.json()["csrf_token"]  # 后续写请求使用


def _headers(csrf: str, match: str | None = None) -> dict[str, str]:
    """作用：组成带 CSRF 和幂等键的请求头。
    输入：csrf 为登录令牌；match 为可选 If-Match。
    输出：请求头字典。
    """
    headers = {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}  # 每次写入使用新键
    if match is not None:
        headers["If-Match"] = match  # 确认时带当前版本
    return headers  # 给写接口


def _ready(client: TestClient, csrf: str) -> str:
    """作用：创建旅行并写入青禾市第 1 版计划。
    输入：client 和 csrf。
    输出：trip_id。
    """
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "青禾市两日"})  # 空旅行
    assert created.status_code == 200, created.text  # 必须建成
    trip_id = created.json()["trip_id"]  # 旅行编号
    seeded = client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"sample": "qinghe"})  # 写入样例
    assert seeded.status_code == 200, seeded.text  # 第 1 版必须成功
    assert seeded.json()["revision"] == 1  # 初始版本
    assert seeded.json()["known_fen"] == 102000  # 1020 元
    return trip_id  # 给后续提案使用


def _user(app):
    """作用：建立本用例账号。
    输入：app 为应用。
    输出：用户名和口令。
    """
    username = f"pl-{uuid.uuid4().hex[:8]}"  # 新账号
    password = "jia-pass"  # 测试口令
    provision_user(app.state.runtime.engine, username, password)  # 写入数据库
    return username, password  # 给登录使用


def test_a07_cancel_tower_after_confirm():
    """作用：验收取消旧塔的确认前后费用和版本。
    输入：无。
    输出：无。通过后写入 A07。
    """
    started = time.perf_counter()  # 计时
    app = _app()  # M07 fixture
    username, password = _user(app)  # 新账号
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            trip_id = _ready(client, csrf)  # 第 1 版 102000
            before = client.get(f"/api/v1/trips/{trip_id}/plan").json()  # 确认前计划
            park = [item for item in before["plan"]["activities"] if item["id"] == "park"][0]  # 公园
            ret = [item for item in before["plan"]["activities"] if item["id"] == "return_station"][0]  # 返程
            assert park["status"] == "visited"  # 公园已到访
            assert ret["locked"] is True  # 返程锁定
            proposed = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"], "keep_locks": True}},
            )  # 提案取消旧塔
            assert proposed.status_code == 200, proposed.text  # 提案生成成功
            body = proposed.json()  # 差异
            assert body["status"] == "needs_confirmation"  # 等待确认
            assert body["facts"]["before_fen"] == 102000  # 变更前 1020 元
            assert body["facts"]["after_fen"] == 94000  # 变更后 940 元
            mid = client.get(f"/api/v1/trips/{trip_id}/plan").json()  # 确认前再读
            assert mid["revision"] == 1 and mid["known_fen"] == 102000  # 确认前原计划不变
            decided = client.post(
                f"/api/v1/proposals/{body['proposal_id']}/decisions",
                headers=_headers(csrf, '"1"'),
                json={"decision": "accept", "base_revision": 1, "preview_ref": body["preview_ref"]},
            )  # 用户确认
            assert decided.status_code == 200, decided.text  # 提交成功
            after = client.get(f"/api/v1/trips/{trip_id}/plan").json()  # 确认后计划
            names = [item["id"] for item in after["plan"]["activities"]]  # 剩余活动
            locked = [item for item in after["plan"]["activities"] if item["id"] == "return_station"][0]  # 返程仍在
            assert decided.json()["revision"] == 2  # 只新增一个版本
            assert after["revision"] == 2  # 当前版本 2
            assert after["known_fen"] == 94000  # 940 元
            assert after["remaining_fen"] == 26000  # 预算还剩 260 元
            assert "old_tower" not in names  # 旧塔已取消
            assert "park" in names and locked["locked"] is True  # 到访和返程都保留
            replay = client.post(
                f"/api/v1/proposals/{body['proposal_id']}/decisions",
                headers={"X-CSRF-Token": csrf, "Idempotency-Key": decided.request.headers["Idempotency-Key"], "If-Match": '"1"'},
                json={"decision": "accept", "base_revision": 1, "preview_ref": body["preview_ref"]},
            )  # 同一确认重放
            assert replay.status_code == 200  # 重放成功
            again = client.get(f"/api/v1/trips/{trip_id}/plan").json()  # 再读版本
            assert again["revision"] == 2  # 没有生成第 3 版
            actual = (
                f"确认前 revision {mid['revision']} known_fen {mid['known_fen']}；"
                f"确认后 revision {after['revision']} known_fen {after['known_fen']} remaining_fen {after['remaining_fen']}；"
                f"活动 {names}；返程 locked={locked['locked']}；重放后 revision {again['revision']}"
            )  # 具体案例结果
            _verdict("A07", "PASS", "确认前 102000，确认后 94000 且只新增一个版本，返程锁定", actual, started)  # 落盘
    finally:
        _close(app)  # 释放连接


def test_b07_conflict_unknown_race_reject_paid():
    """作用：验收冲突、缺价、并发确认、拒绝和已付门票。
    输入：无。
    输出：无。通过后写入 B07。
    """
    started = time.perf_counter()  # 计时
    app = _app()  # M07 fixture
    username, password = _user(app)  # 新账号
    notes = []  # 收集具体结果
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            trip_id = _ready(client, csrf)  # 第 1 版
            conflict = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={
                    "base_revision": 1,
                    "goal": {
                        "add_activities": [{"id": "late_stop", "name": "末站", "day": 2, "start": "16:55", "end": "16:58", "status": "planned", "locked": False, "reservation": False}],
                        "remaining_to_return_s": 300,
                        "return_travel_s": 1200,
                        "last_activity_s": 60,
                    },
                },
            )  # 与返程冲突
            assert conflict.status_code == 200, conflict.text  # 提案接口仍返回差异
            assert conflict.json()["status"] == "conflict"  # 校验冲突
            assert "RETURN_CONFLICT" in conflict.json()["reasons"]  # 原因码
            still = client.get(f"/api/v1/trips/{trip_id}/plan").json()  # 版本不动
            assert still["revision"] == 1 and still["known_fen"] == 102000  # 冲突不改计划
            notes.append(f"冲突提案 status={conflict.json()['status']} reasons={conflict.json()['reasons']} revision={still['revision']}")  # 记录

            missing = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={"base_revision": 1, "goal": {"clear_cost_slots": [2]}},
            )  # 去掉酒店价格
            assert missing.json()["status"] == "incomplete"  # 待核实
            assert missing.json()["remaining_fen"] is None  # 余额为空，不写成 0
            notes.append(f"缺价提案 status={missing.json()['status']} remaining_fen={missing.json()['remaining_fen']}")  # 记录

            rejected = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"]}},
            )  # 可确认提案
            deny = client.post(
                f"/api/v1/proposals/{rejected.json()['proposal_id']}/decisions",
                headers=_headers(csrf, '"1"'),
                json={"decision": "reject", "base_revision": 1, "preview_ref": rejected.json()["preview_ref"]},
            )  # 用户拒绝
            kept = client.get(f"/api/v1/trips/{trip_id}/plan").json()  # 拒绝后计划
            assert deny.status_code == 200 and kept["revision"] == 1 and kept["known_fen"] == 102000  # 原值不变
            notes.append(f"拒绝后 revision={kept['revision']} known_fen={kept['known_fen']}")  # 记录

            race_prop = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"]}},
            ).json()  # 给并发确认用
            results = []  # 两路结果

            def _accept():
                """作用：用独立客户端提交同一次确认。
                输入：无。读取外层提案。
                输出：无。把状态码和正文放进 results。
                """
                with TestClient(app) as other:
                    token = _login(other, username, password)  # 同一账号另一会话
                    response = other.post(
                        f"/api/v1/proposals/{race_prop['proposal_id']}/decisions",
                        headers=_headers(token, '"1"'),
                        json={"decision": "accept", "base_revision": 1, "preview_ref": race_prop["preview_ref"]},
                    )  # 同时确认
                    results.append((response.status_code, response.json()))  # 记下结果

            threads = [threading.Thread(target=_accept), threading.Thread(target=_accept)]  # 两端
            for thread in threads:
                thread.start()  # 同时出发
            for thread in threads:
                thread.join()  # 等两边结束
            codes = sorted(item[0] for item in results)  # 状态码
            revisions = [item[1].get("revision") for item in results if item[0] == 200]  # 成功响应里的版本
            plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()  # 最终计划
            assert plan["revision"] == 2 and plan["known_fen"] == 94000  # 只升一版
            same_result = codes == [200, 200] and revisions == [2, 2]  # 两路都读到同一新版本
            conflicted = 200 in codes and any(code in {409, 412} for code in codes)  # 或另一路版本冲突
            assert same_result or conflicted  # 文档允许 409/412 或同一幂等结果
            notes.append(f"并发确认状态码 {codes} 成功版本 {revisions} 最终 revision={plan['revision']} known_fen={plan['known_fen']}")  # 记录

        app2 = _app()  # 已付门票用另一趟，避免版本已被并发改掉
        user2, pass2 = _user(app2)  # 新账号
        try:
            with TestClient(app2) as client:
                csrf = _login(client, user2, pass2)  # 登录
                trip_id = _ready(client, csrf)  # 新样例
                paid = client.post(
                    f"/api/v1/trips/{trip_id}/expenses",
                    headers=_headers(csrf),
                    json={"slot": 4, "amount_fen": 8000, "source": "user", "refund_status": "unknown"},
                )  # 旧塔门票已付，退款未知
                assert paid.status_code == 200, paid.text  # 记账成功
                proposed = client.post(
                    f"/api/v1/trips/{trip_id}/proposals",
                    headers=_headers(csrf),
                    json={"base_revision": 1, "goal": {"remove_activity_ids": ["old_tower"]}},
                ).json()  # 再提案取消
                assert proposed["facts"]["after_fen"] == 102000  # 已付不能直接扣除
                accepted = client.post(
                    f"/api/v1/proposals/{proposed['proposal_id']}/decisions",
                    headers=_headers(csrf, '"1"'),
                    json={"decision": "accept", "base_revision": 1, "preview_ref": proposed["preview_ref"]},
                )  # 确认取消活动
                after = client.get(f"/api/v1/trips/{trip_id}/plan").json()  # 确认后
                assert accepted.status_code == 200  # 可以取消活动
                assert after["known_fen"] == 102000  # 实付保留
                notes.append(f"已付门票取消后 known_fen={after['known_fen']} revision={after['revision']}")  # 记录
        finally:
            _close(app2)  # 释放第二套应用
        _verdict("B07", "PASS", "冲突、缺价、拒绝、并发确认和已付门票都有明确结果", "；".join(notes), started)  # 落盘
    finally:
        _close(app)  # 释放连接


def test_x07_return_window_and_unapproved_cost():
    """作用：验收返程窗口不足和未同意消费时版本不动。
    输入：无。
    输出：无。通过后写入 X07。
    """
    started = time.perf_counter()  # 计时
    app = _app()  # M07 fixture
    username, password = _user(app)  # 新账号
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            trip_id = _ready(client, csrf)  # 第 1 版
            window = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={
                    "base_revision": 1,
                    "goal": {
                        "add_activities": [{"id": "theme_last", "name": "主题末站", "day": 2, "start": "16:55", "end": "16:56", "status": "planned", "locked": False, "reservation": False}],
                        "remaining_to_return_s": 300,
                        "return_travel_s": 1200,
                        "last_activity_s": 60,
                    },
                },
            )  # 返程前 5 分钟，回站 20 分钟
            spend = client.post(
                f"/api/v1/trips/{trip_id}/proposals",
                headers=_headers(csrf),
                json={"base_revision": 1, "goal": {"extra_cost_fen": 2000, "add_activities": [{"id": "snack", "name": "加购点心", "day": 1, "start": "17:00", "end": "17:10", "status": "planned", "locked": False, "reservation": False}]}},
            )  # 未同意消费
            plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()  # 当前计划
            assert window.json()["status"] == "conflict"  # 窗口拒绝
            assert "RETURN_CONFLICT" in window.json()["reasons"]  # 返程冲突
            assert spend.json()["status"] == "conflict"  # 消费拒绝
            assert "UNAPPROVED_COST" in spend.json()["reasons"]  # 未同意消费
            assert plan["revision"] == 1 and plan["known_fen"] == 102000  # 版本不动
            actual = (
                f"窗口提案 status={window.json()['status']} reasons={window.json()['reasons']}；"
                f"消费提案 status={spend.json()['status']} reasons={spend.json()['reasons']}；"
                f"计划 revision={plan['revision']} known_fen={plan['known_fen']}"
            )  # 具体案例结果
            _verdict("X07", "PASS", "返程冲突和未同意消费均拒绝，行程版本不动", actual, started)  # 落盘
    finally:
        _close(app)  # 释放连接
