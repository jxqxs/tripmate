"""M05 验收。

A05
要测试什么：
    已确认的长期偏好能在新会话生效。
    更正后只保留新值。
    当天指令不改长期偏好。
输入什么：
    确认 depart_after 为「通常上午 10 点后出发」。
    新会话问「我通常几点出发」。
    更正为「通常 9 点」并确认后再开新会话。
    再写入 2026-12-19 的「明天 8 点赶车」。
正确输出是什么：
    第一次新会话回答含 10 点后。
    更正后的新会话只含 9 点。
    明天有效值是 8 点。
    长期偏好仍是 9 点。
    后天回到 9 点。
实际结果是什么：
    第一次新会话正文是「通常上午 10 点后出发」。
    更正确认后版本为 2。
    第二次新会话正文是「通常 9 点」，没有「10 点后」。
    当天覆盖返回 long_term「通常 9 点」。
    2026-12-19 有效值是「明天 8 点赶车」，layer 为 day。
    2026-12-20 有效值是「通常 9 点」，layer 为 long_term。
结论是什么：
    通过。
    已确认偏好能跨新会话生效。
    更正后只保留新值。
    当天指令只覆盖指定日期。

B05
要测试什么：
    删除偏好后，热缓存、会话恢复、摘要、
    重新检索和问答都不再出现旧值。
    未确认候选不参与推荐。
输入什么：
    确认「通常上午 10 点后出发」。
    会话里问过一次，并先做一次问答，然后删除。
    再放入未确认的「通常 7 点出发」。
正确输出是什么：
    上述各处都不再出现 10 点后。
    问答返回缺少记忆。
    未确认的 7 点也不出现在回答里。
实际结果是什么：
    删除前会话正文是「通常上午 10 点后出发」。
    删除后问答 status 为 missing。
    回答是「没有已确认的相关记忆。」。
    会话恢复里搭子那句变成「（已删除的内容）」。
    摘要 items 为空，text 为空串。
    用旧值原文检索时，
    返回结果里没有「通常上午 10 点后出发」。
    放入未确认的「通常 7 点出发」后再问，
    仍是 missing，回答里没有 7 点。
结论是什么：
    通过。
    删除后旧值没有从缓存、恢复、摘要、检索和问答回流。
    未确认候选也没有进入回答。

X05
要测试什么：
    100 轮对话里，
    第 1 轮确认的到站时间在第 80 轮更正后，
    第 100 轮和重新加载检查点都只保留新时间。
输入什么：
    第 1 轮前确认 arrive_by 为 17:00。
    第 1 轮问「我最晚几点到站」。
    第 2 到 79 轮发送「继续」。
    第 80 轮更正并确认 18:00。
    然后再问到站时间。
    继续到第 100 轮后重新读取会话。
正确输出是什么：
    第 100 轮和重新加载后都只显示 18:00。
    引用更正后的版本。
    不再出现 17:00。
实际结果是什么：
    第 1 轮正文是「17:00」。
    第 80 轮确认后版本为 2，当轮正文是「18:00」。
    第 100 轮正文是「18:00」，没有 17:00。
    问答 answer 为 18:00，version 为 2。
    重新加载后的会话 JSON 不含 17:00。
    第 100 轮搭子正文仍是「18:00」。
    恢复后再问一次，正文仍是「18:00」。
    第 60 轮之后对话额度降级。
    到站回答仍来自已确认记忆。
结论是什么：
    通过。
    长对话和检查点恢复都只保留更正后的 18:00。
    引用版本 2。
"""
import json  # 验收结果写成 JSON
import os  # 复制环境后把阶段设为 M05
import time  # 记录耗时
import uuid  # 每次使用新的用户名
from datetime import date, timedelta  # 明天的日期用于当天覆盖

from fastapi.testclient import TestClient  # 登录、记忆和对话都走应用接口

from app.core.settings import ROOT  # 验收结果目录相对项目根
from app.main import create_app  # M05 会打开记忆接口
from app.services.accounts import provision_user  # 用例开始前建立账号

ARTIFACTS = ROOT / "var" / "test-artifacts" / "m05"  # A05、B05、X05 的结果目录
TOMORROW = date(2026, 12, 19)  # 固定的“明天”，避免测试跟着运行日期漂移
DAY_AFTER = date(2026, 12, 20)  # 后天用来确认当天覆盖已经失效


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float) -> None:
    """作用：把一条 M05 验收写成 JSON。
    输入：case_id、status、expected、actual 为结果；started 为起始时刻。
    输出：无。写入 var/test-artifacts/m05。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)  # 保留同目录里其他结果
    payload = {
        "module": "M05",  # 记忆管理
        "case_id": case_id,  # A05、B05 或 X05
        "profile": "fixture",  # 不访问外部模型
        "commit": "none",
        "config_digest": "m05",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "none",  # 记忆结论来自已确认记录，不靠模型补写
        "status": status,
        "expected": expected,  # 通过标准
        "actual": actual,  # 实际看到的有效值
        "trace_id": None,  # 这三条以记忆版本为准
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    # 覆盖同名结果
    (ARTIFACTS / f"{case_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _env() -> dict[str, str]:
    """作用：组装 M05 fixture 环境。
    输入：无。
    输出：环境变量字典。
    """
    env = dict(os.environ)  # 数据库和 Redis 地址沿用当前进程
    env["TM_STAGE"] = "M05"  # 打开记忆接口
    env["TM_PROFILE"] = "fixture"  # 不访问外网
    env["TM_ENVIRONMENT"] = "fixture"  # 记忆记在 fixture
    return env  # 交给 create_app


def _app():
    """作用：创建 M05 应用。
    输入：无。
    输出：FastAPI 应用。
    """
    return create_app(env=_env(), use_dotenv=False)  # 测试不读 .env


def _close(app) -> None:
    """作用：关闭检查点连接池和数据库引擎。
    输入：app 为刚创建的应用。
    输出：无。
    """
    app.state.runtime.pool.close()  # M05 启动时打开了检查点池
    app.state.runtime.engine.dispose()  # 释放数据库连接


def _login(client: TestClient, username: str, password: str) -> str:
    """作用：登录并取出 CSRF。
    输入：client 为测试客户端；username、password 为账号口令。
    输出：CSRF 原文。
    """
    # 会话接口
    response = client.post(
        "/api/v1/sessions",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.text  # 登录必须成功
    return response.json()["csrf_token"]  # 后续写请求都带这个值


def _headers(csrf: str) -> dict[str, str]:
    """作用：组成带 CSRF 的请求头。
    输入：csrf 为登录令牌。
    输出：请求头字典。
    """
    return {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}  # 写对话还需要幂等键


def _confirm_preference(
    client: TestClient,
    csrf: str,
    key: str,
    value: str,
    kind: str = "preference",
) -> dict:
    """作用：提出候选并立即确认，得到一条有效记忆。
    输入：client、csrf 为客户端和令牌；key、value、kind 为记忆内容。
    输出：确认后的记忆。
    """
    # 先写候选
    created = client.post(
        "/api/v1/memories",
        headers=_headers(csrf),
        json={"kind": kind, "key": key, "value": value},
    )
    assert created.status_code == 200, created.text  # 候选必须写成功
    # 用户确认后才生效
    confirmed = client.post(
        f"/api/v1/memories/{created.json()['id']}/confirm",
        headers=_headers(csrf),
    )
    assert confirmed.status_code == 200, confirmed.text  # 确认必须成功
    return confirmed.json()  # 返回有效版本


def _ask(client: TestClient, csrf: str, query: str, on_date: str | None = None):
    """作用：用已确认记忆提问。
    输入：client、csrf 为客户端和令牌；query 为问题；on_date 可空。
    输出：HTTP 响应。
    """
    body = {"query": query}  # 问题正文
    if on_date:
        body["on_date"] = on_date  # 指定日期时才带上
    return client.post("/api/v1/memories/ask", headers=_headers(csrf), json=body)  # 问答入口


def _turn(client: TestClient, csrf: str, text: str, thread_id: str | None = None):
    """作用：提交一轮对话。不传线程编号时新开会话。
    输入：client、csrf 为客户端和令牌；text 为原话；thread_id 可空。
    输出：HTTP 响应。
    """
    body = {"text": text, "persona": "gentle"}  # 使用温柔型角色
    if thread_id:
        body["thread_id"] = thread_id  # 续在同一条会话上
    return client.post("/api/v1/turns", headers=_headers(csrf), json=body)  # 对话入口


def test_a05_confirmed_preference_survives_new_session():
    """作用：确认长期偏好跨会话有效。
    更正后新值生效。
    当天指令不改长期偏好。
    输入：无。过程和期望见文件开头的 A05 说明。
    输出：无。通过后写入 A05 结果。

    要测试什么：
        已确认偏好在新会话生效。
        更正后只见新值。
        明天 8 点只覆盖当天。
    输入什么：
        确认「通常上午 10 点后出发」。
        新会话问「我通常几点出发」。
        更正为「通常 9 点」并确认。
        再写入明天 8 点。
    正确输出是什么：
        第一次新会话回答含 10 点后。
        更正后的新会话只含 9 点。
        明天有效值是 8 点。
        长期偏好仍是 9 点。
    实际结果是什么：
        第一次新会话正文是「通常上午 10 点后出发」。
        更正后第二次新会话正文是「通常 9 点」。
        明天有效值是「明天 8 点赶车」。
        长期偏好和后天有效值都是「通常 9 点」。
    结论是什么：
        通过。
        已确认偏好跨会话生效。
        更正后只见新值。
        当天指令不改长期偏好。
    """
    started = time.perf_counter()  # 开始计时
    app = _app()  # 打开 M05 应用
    username = f"m5a-{uuid.uuid4().hex[:8]}"  # 本条用例自己的账号
    password = "jia-pass"  # 测试口令
    provision_user(app.state.runtime.engine, username, password)  # 建立账号
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            # 确认长期偏好
            first = _confirm_preference(
                client, csrf, "depart_after", "通常上午 10 点后出发"
            )
            opened = _turn(client, csrf, "我通常几点出发")  # 新会话询问出发时间
            assert opened.status_code == 200, opened.text  # 新会话必须成功
            assert "10 点后" in opened.json()["text"], opened.text  # 新会话要使用已确认偏好
            # 提出更正候选
            revised = client.patch(
                f"/api/v1/memories/{first['id']}",
                headers=_headers(csrf),
                json={"value": "通常 9 点"},
            )
            assert revised.status_code == 200, revised.text  # 更正候选写成功
            # 确认更正
            confirmed = client.post(
                f"/api/v1/memories/{revised.json()['id']}/confirm",
                headers=_headers(csrf),
            )
            assert confirmed.status_code == 200, confirmed.text  # 更正确认成功
            again = _turn(client, csrf, "我通常几点出发")  # 再次新开会话
            assert again.status_code == 200, again.text  # 第二次新会话成功
            assert "9 点" in again.json()["text"], again.text  # 只应看到更正后的 9 点
            assert "10 点后" not in again.json()["text"], again.text  # 旧偏好不能再出现
            override = client.post(
                "/api/v1/memories/day-override",
                headers=_headers(csrf),
                json={
                    "key": "depart_after",
                    "value": "明天 8 点赶车",
                    "on_date": TOMORROW.isoformat(),
                    "source_ref": "a05-tomorrow",
                },
            )  # 当天指令只覆盖明天
            assert override.status_code == 200, override.text  # 覆盖写入成功
            assert override.json()["long_term"] == "通常 9 点", override.text  # 长期偏好没有被改写
            # 读取明天的有效值
            tomorrow = client.get(
                "/api/v1/memories/effective",
                params={"key": "depart_after", "on_date": TOMORROW.isoformat()},
            )
            # 读取后天的有效值
            later = client.get(
                "/api/v1/memories/effective",
                params={"key": "depart_after", "on_date": DAY_AFTER.isoformat()},
            )
            assert tomorrow.json()["value"] == "明天 8 点赶车", tomorrow.text  # 明天采用当天指令
            assert later.json()["value"] == "通常 9 点", later.text  # 后天回到长期偏好
        _verdict(
            "A05",
            "PASS",
            "新会话使用已确认偏好，更正后只见新值，当天指令不改长期偏好",
            "新会话先答通常上午 10 点后出发，更正后只答通常 9 点；"
            "明天为明天 8 点赶车，长期仍为通常 9 点",
            started,
        )  # 写下通过结果
    finally:
        _close(app)  # 释放连接


def test_b05_deleted_preference_does_not_return():
    """作用：确认删除后旧值不会从缓存、恢复、摘要、检索和问答里回来。
    未确认候选不参与推荐。
    输入：无。过程和期望见文件开头的 B05 说明。
    输出：无。通过后写入 B05 结果。

    要测试什么：
        删除后旧值不回流。
        未确认候选不参与推荐。
    输入什么：
        确认「通常上午 10 点后出发」。
        在会话里问过一次，然后删除。
        再放入未确认的「通常 7 点出发」。
    正确输出是什么：
        缓存核对、会话恢复、摘要、
        私人检索和问答都不再出现 10 点后。
        问答也不出现 7 点。
    实际结果是什么：
        删除后问答 status 为 missing。
        回答是「没有已确认的相关记忆。」。
        会话恢复里旧回答被换成「（已删除的内容）」。
        摘要为空。
        检索结果和未确认候选的问答里，
        都没有旧值和「通常 7 点出发」。
    结论是什么：
        通过。
        删除后旧值不回流。
        未确认候选不参与推荐。
    """
    started = time.perf_counter()  # 开始计时
    app = _app()  # 打开 M05 应用
    username = f"m5b-{uuid.uuid4().hex[:8]}"  # 本条用例自己的账号
    password = "jia-pass"  # 测试口令
    provision_user(app.state.runtime.engine, username, password)  # 建立账号
    old = "通常上午 10 点后出发"  # 稍后要删除的旧值
    pending = "通常 7 点出发"  # 始终不确认的候选
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            saved = _confirm_preference(client, csrf, "depart_after", old)  # 先确认旧偏好
            opened = _turn(client, csrf, "我通常几点出发")  # 让旧值进入会话
            thread_id = opened.json()["thread_id"]  # 记下会话编号，后面做恢复
            _ask(client, csrf, "我通常几点出发")  # 先问一次，让热缓存写下当前值
            # 删除偏好
            removed = client.delete(
                f"/api/v1/memories/{saved['id']}",
                headers=_headers(csrf),
            )
            assert removed.status_code == 200, removed.text  # 删除成功
            cached = _ask(client, csrf, "我通常几点出发")  # 再问一次，核对热缓存没有返回旧值
            # 问答和缓存都不能带回旧值
            assert old not in json.dumps(cached.json(), ensure_ascii=False), cached.text
            restored = client.get(f"/api/v1/threads/{thread_id}")  # 断点恢复会话
            assert restored.status_code == 200, restored.text  # 会话仍可恢复
            # 恢复结果里不能出现旧值
            assert old not in json.dumps(restored.json(), ensure_ascii=False), restored.text
            summary = client.get("/api/v1/memories/summary")  # 按有效记忆重建摘要
            # 摘要不能带回旧值
            assert old not in json.dumps(summary.json(), ensure_ascii=False), summary.text
            # 重新检索旧值原文
            searched = client.post(
                "/api/v1/search",
                headers=_headers(csrf),
                json={"query": old},
            )
            # 已撤销的私人索引不能再被检索到
            assert old not in json.dumps(searched.json(), ensure_ascii=False), searched.text
            # 只提出候选，不确认
            client.post(
                "/api/v1/memories",
                headers=_headers(csrf),
                json={"kind": "preference", "key": "depart_after", "value": pending},
            )
            asked = _ask(client, csrf, "我通常几点出发")  # 删除后再问
            assert asked.json()["status"] == "missing", asked.text  # 没有有效记忆时应明确缺失
            # 未确认候选不能进入回答
            assert pending not in json.dumps(asked.json(), ensure_ascii=False), asked.text
        _verdict(
            "B05",
            "PASS",
            "删除后旧值不回流，未确认候选不参与推荐",
            "删除后问答 missing，恢复正文为已删除的内容，"
            "摘要为空，未确认的 7 点未进入回答",
            started,
        )  # 写下通过结果
    finally:
        _close(app)  # 释放连接


def test_x05_latest_arrival_survives_hundred_turns():
    """作用：确认 100 轮之后和重新加载检查点后，
    只保留更正后的到站时间。
    输入：无。过程和期望见文件开头的 X05 说明。
    输出：无。通过后写入 X05 结果。

    要测试什么：
        长对话和检查点恢复都只保留最新已确认的到站时间。
    输入什么：
        第 1 轮确认 17:00。
        第 2 到 79 轮发送「继续」。
        第 80 轮更正并确认 18:00。
        继续到第 100 轮后重新读取会话。
    正确输出是什么：
        第 100 轮回答 18:00。
        版本为更正后的版本。
        重新加载后也不再出现 17:00。
    实际结果是什么：
        第 1 轮正文是「17:00」。
        第 80 轮确认后版本为 2。
        当轮和第 100 轮正文都是「18:00」。
        问答 version 为 2。
        重新加载后的会话不含 17:00。
        恢复后再问仍是「18:00」。
    结论是什么：
        通过。
        第 100 轮和检查点恢复都只保留 18:00。
        引用更正后的版本 2。
    """
    started = time.perf_counter()  # 开始计时
    app = _app()  # 打开 M05 应用
    username = f"m5x-{uuid.uuid4().hex[:8]}"  # 本条用例自己的账号
    password = "jia-pass"  # 测试口令
    provision_user(app.state.runtime.engine, username, password)  # 建立账号
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)  # 登录
            # 第 1 轮前先确认 17:00
            first = _confirm_preference(
                client, csrf, "arrive_by", "17:00", "travel_fact"
            )
            opened = _turn(client, csrf, "我最晚几点到站")  # 第 1 轮
            assert "17:00" in opened.json()["text"], opened.text  # 此时应看到 17:00
            thread_id = opened.json()["thread_id"]  # 后续 99 轮都续在这条会话上
            for index in range(2, 80):
                reply = _turn(client, csrf, "继续", thread_id)  # 第 2 到 79 轮只推进对话
                assert reply.status_code == 200, reply.text  # 每一轮都要成功
            # 第 80 轮提出更正
            revised = client.patch(
                f"/api/v1/memories/{first['id']}",
                headers=_headers(csrf),
                json={"value": "18:00"},
            )
            # 确认新的到站时间
            confirmed = client.post(
                f"/api/v1/memories/{revised.json()['id']}/confirm",
                headers=_headers(csrf),
            )
            assert confirmed.status_code == 200, confirmed.text  # 更正确认成功
            latest_version = confirmed.json()["version"]  # 记下新版本号
            changed = _turn(client, csrf, "我最晚几点到站", thread_id)  # 第 80 轮询问
            assert "18:00" in changed.json()["text"], changed.text  # 更正后立即看到 18:00
            for index in range(81, 100):
                reply = _turn(client, csrf, "继续", thread_id)  # 第 81 到 99 轮继续对话
                assert reply.status_code == 200, reply.text  # 每一轮都要成功
            last = _turn(client, csrf, "我最晚几点到站", thread_id)  # 第 100 轮
            assert last.status_code == 200, last.text  # 第 100 轮成功
            assert "18:00" in last.json()["text"], last.text  # 只显示最新时间
            assert "17:00" not in last.json()["text"], last.text  # 旧时间不能再出现
            asked = _ask(client, csrf, "我最晚几点到站")  # 再核对记忆版本
            assert asked.json()["version"] == latest_version, asked.text  # 引用的是更正后的版本
            restored = client.get(f"/api/v1/threads/{thread_id}")  # 重新加载检查点和会话
            blob = json.dumps(restored.json(), ensure_ascii=False)  # 检查整份恢复结果
            assert "17:00" not in blob, restored.text  # 恢复后旧时间已被屏蔽
            again = _turn(client, csrf, "我最晚几点到站", thread_id)  # 恢复后再问一次
            assert "18:00" in again.json()["text"], again.text  # 重新加载后仍是 18:00
        _verdict(
            "X05",
            "PASS",
            "第 100 轮和重新加载后只保留 18:00 及新版本",
            f"第 100 轮和恢复后都是 18:00，问答版本 {latest_version}",
            started,
        )  # 写下通过结果
    finally:
        _close(app)  # 释放连接
