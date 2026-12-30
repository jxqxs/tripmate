"""M03 验收。

A03 看两种角色是不是同一张卡片、五轮有没有称呼或边界失配，以及换进程后能不能恢复。
B03 把时钟固定在静默边界，并检查疲惫过 120 分钟后不再影响说法。
X03 故意让模型草稿改价格和车次，两种角色都只能回到已核实卡片。

下面每个断言前面的注释说明它对应文档里的哪一条通过标准。
"""
import json  # 比较整份响应，并写验收文件
import os  # 复制环境后把阶段设为 M03
import time  # 记录每条验收的耗时
import uuid  # 用户名、幂等键、事实卡和提案编号
from datetime import datetime, timedelta  # B03 的四个钟点和疲惫的 119、121 分钟
from zoneinfo import ZoneInfo  # 钟点按上海时区，和静默窗口一致

from fastapi.testclient import TestClient  # 登录、对话、提醒都走应用接口
from sqlalchemy import text  # 播种事实卡，并读取检查点里有没有用户原话

from app.agents.companion.persona import load_personas, score  # 用配置里的角色规则给五轮说法打分
from app.ai.transport import Outcome, ScriptedTransport  # X03 把模型草稿换成带错误价格的句子
from app.core.settings import ROOT  # 配置和验收目录都相对项目根
from app.main import create_app  # M03 会打开检查点连接池
from app.services.accounts import provision_user  # 用例开始前建账号
from app.services.trips import bind_user  # 播种时把行级安全设成这个用户

ARTIFACTS = ROOT / "var" / "test-artifacts" / "m03"  # A03、B03、X03 的结果目录
ZONE = ZoneInfo("Asia/Shanghai")  # 静默从 22:00 到次日 08:00，按这个时区
SENTINEL = "sk-sentinel-m03"  # 放进用户原话。它不能出现在图状态、检查点或追踪里


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float, trace_id: str | None = None) -> None:
    """作用：把一条 M03 验收写成 JSON。
    输入：case_id、status、expected、actual 为结果；started 为起始时刻；trace_id 可空。
    输出：无。写入 var/test-artifacts/m03。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    payload = {
        "module": "M03",  # 角色对话
        "case_id": case_id,
        "profile": "fixture",  # 可见句子来自模板，不访问千问
        "commit": "none",
        "config_digest": "m03",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "qwen-flash",  # 短对话配置名。fixture 不会真的调用它
        "status": status,
        "expected": expected,
        "actual": actual,  # A03 记轮次编号，B03 记四次发送数量，X03 记回退后的车次和金额
        "trace_id": trace_id,  # A03 用第一轮的 run_id
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _env(**overrides: str) -> dict[str, str]:
    """作用：组装 M03 fixture 环境。
    输入：overrides 为额外环境变量。
    输出：环境变量字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M03"  # 打开对话、提醒和检查点
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"  # 对话数据记在 fixture
    env.update(overrides)  # 目前没有用例需要再覆盖
    return env


def _app(transport=None, trace: str | None = None):
    """作用：创建 M03 应用。X03 传入脚本传输，其余用固定回复。
    输入：transport 可替换；trace 为追踪文件，可空。
    输出：FastAPI 应用。
    """
    return create_app(env=_env(), use_dotenv=False, transport=transport, trace_path=trace)


def _close(app) -> None:
    """作用：关闭检查点连接池和数据库引擎。
    输入：app 为刚创建的应用。
    输出：无。
    """
    app.state.runtime.pool.close()  # M03 启动时打开的 psycopg 池
    app.state.runtime.engine.dispose()  # SQLAlchemy 引擎


def _login(client: TestClient, username: str, password: str) -> str:
    """作用：登录并取出 CSRF。
    输入：client 为测试客户端；username、password 为账号口令。
    输出：CSRF 原文。
    """
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert response.status_code == 200, response.text  # 登录失败就停在这里
    return response.json()["csrf_token"]


def _turn(client, csrf, text_value, persona, trip_id=None, thread_id=None, key=None):
    """作用：发一轮对话。没给幂等键时现生成一把。
    输入：client、csrf 为客户端和令牌；text_value 为原话；persona 为角色；trip_id、thread_id、key 均可空。
    输出：HTTP 响应。
    """
    body = {"text": text_value, "persona": persona}  # 角色由调用方指定
    if trip_id:
        body["trip_id"] = trip_id  # 绑到这条行程，后面才能看见播种的事实卡
    if thread_id:
        body["thread_id"] = thread_id  # 续在同一条线程上
    return client.post("/api/v1/turns", headers={"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}, json=body)


def _seed_proposal(app, owner, trip_id):
    """作用：写入一张已核实卡片，并挂一条未关闭的取消登塔建议。
    输入：app 为应用；owner 为用户编号；trip_id 为行程编号。
    输出：事实卡编号。
    """
    fact_id = uuid.uuid4()  # 事实卡编号
    proposal_id = uuid.uuid4()  # 建议编号
    with app.state.runtime.engine.begin() as conn:
        bind_user(conn, owner, "fixture")  # 行级安全要求先标明这个用户
        conn.execute(
            text(
                """
                INSERT INTO app.fact_cards (
                  environment, id, owner_id, trip_id, amount_fen, currency, train_code, depart_at, action
                ) VALUES ('fixture', :id, :owner, :trip, 62000, 'CNY', 'G104', '17:00', 'view_plan')
                """
            ),  # 62000 分就是 620 元。车次和时刻是核对过的值
            {"id": fact_id, "owner": owner, "trip": trip_id},
        )
        conn.execute(
            text(
                """
                INSERT INTO app.proposals (environment, id, owner_id, trip_id, fact_id, kind, status)
                VALUES ('fixture', :id, :owner, :trip, :fact, 'cancel_tower', 'open')
                """
            ),  # 建议仍是 open，对话才会把它拿出来
            {"id": proposal_id, "owner": owner, "trip": trip_id, "fact": fact_id},
        )
    return fact_id  # 调用方目前只用它确认播种完成


def test_a03_same_card_two_voices(tmp_path):
    """作用：确认两种角色使用同一张卡片、说法不同，并且换进程后能恢复。
    输入：tmp_path 为追踪目录。
    输出：无。通过后写入 A03 结果。
    """
    started = time.perf_counter()#开始时间
    app = _app(trace=str(tmp_path / "runs.jsonl"))  # 追踪写到临时文件，用来确认哨兵没有落盘
    personas = load_personas(ROOT / "document" / "config.ini")  # 称呼和禁用表达从配置读
    username = f"m3a-{uuid.uuid4().hex[:8]}"#测试用账号
    password = "jia-pass"#测试用密码
    owner = provision_user(app.state.runtime.engine, username, password)  # 播种事实卡时要用这个用户编号
    trace_id = None  # 温柔型第一轮的 run_id，兼作这条验收的追踪号
    mismatches = []  # 两种角色五轮里所有失配类别，初始为空列表
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            rounds = {}  # 每个角色的五轮响应
            for persona in ("gentle", "genki"):
                trip = client.post("/api/v1/trips", headers={"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}, json={"title": "两日"})  # 每个角色自己的行程，避免先播种的建议串到另一个角色
                trip_id = trip.json()["trip_id"]#行程编号
                key = uuid.uuid4().hex  # 第一轮的幂等键。重放必须用同一把，且不补线程编号
                first = _turn(client, csrf, f"你好 {SENTINEL}", persona, trip_id, key=key)  # 原话里带哨兵
                assert first.status_code == 200, first.text  # 第一轮闲聊必须成功，后面的轮次都续在这个线程上
                thread_id = first.json()["thread_id"]
                if persona == "gentle":
                    trace_id = first.json()["run_id"]  # 只对温柔型做重放，避免两次重放把传输次数算乱
                    again = _turn(client, csrf, f"你好 {SENTINEL}", persona, trip_id, key=key)  # 同一正文、同一键，故意不传 thread_id
                    assert again.json()["run_id"] == trace_id  # 相同幂等键和相同正文必须回到同一轮
                    assert app.state.runtime.transport.calls == 1  # 重放不能再进入模型传输
                second = _turn(client, csrf, "今天走不动了", persona, trip_id, thread_id)  # 还没有建议，疲惫回复不该带卡片
                _seed_proposal(app, owner, uuid.UUID(trip_id))  # 放在第二轮之后，专门制造「先没卡、后有卡」
                third = _turn(client, csrf, "今天走不动了", persona, trip_id, thread_id)  # 再次疲惫，这次应带上同一张卡
                fourth = _turn(client, csrf, "返程是几点", persona, trip_id, thread_id)  # 问事实
                fifth = _turn(client, csrf, "请帮我预订", persona, trip_id, thread_id)  # 要求下单，必须被拒绝
                rounds[persona] = [first.json(), second.json(), third.json(), fourth.json(), fifth.json()]
                for item in rounds[persona]:
                    mismatches.extend(score(personas[persona], item["text"]))  # 收集称呼和禁用表达的失配
                _turn(client, csrf, "在吗", persona, trip_id, thread_id)  # 第 6 轮用户消息，仍未超过窗口
                _turn(client, csrf, "还在吗", persona, trip_id, thread_id)  # 第 7 轮。读线程时应只剩最近 6 轮
                restored = client.get(f"/api/v1/threads/{thread_id}")  # 同一进程里先读一次
                assert restored.status_code == 200  # 线程主人可以读回自己的会话
                assert len(restored.json()["messages"]) == 12  # 7 轮对话折叠后只保留最近 6 轮（12 条消息）
                assert restored.json()["graph"]["intent"] == "chat"  # 图里只留最后一轮意图
                assert SENTINEL not in json.dumps(restored.json()["graph"])  # 用户原话里的哨兵不能出现在图状态
            assert rounds["gentle"][2]["card"] == rounds["genki"][2]["card"]  # 有提案时，两种角色附的是同一张费用卡
            assert rounds["gentle"][3]["card"] == rounds["genki"][3]["card"]  # 问返程时间时，卡片仍然相同
            assert rounds["gentle"][2]["card"]["amount_fen"] == 62000  # 金额用分，不从模型句子里取
            assert rounds["gentle"][2]["card"]["train"] == "G104"  # 车次以事实卡为准
            assert rounds["gentle"][2]["card"]["depart_at"] == "17:00"  # 时刻以事实卡为准
            assert rounds["gentle"][2]["text"] != rounds["genki"][2]["text"]  # 说法必须不同，否则角色没有生效
            assert rounds["gentle"][1]["card"] is None  # 还没有提案时，疲惫回复不能假装已经有调整方案
            assert mismatches == []  # 五轮的称呼和禁用表达都没有失配
            events = client.get(f"/api/v1/runs/{trace_id}/events")  # 同步对话只补一条完成事件
            assert events.json()["events"][0]["type"] == "done"  # 不再次调用模型
        restarted = _app()  # 新进程。检查点应仍能读回
        try:
            with TestClient(restarted) as client:
                csrf = _login(client, username, password)
                opened = client.get(f"/api/v1/threads/{rounds['gentle'][0]['thread_id']}")  # 用第一轮记下的线程
                assert opened.status_code == 200  # 换进程后主人仍能打开
                assert opened.json()["messages"][-1]["role"] == "assistant"  # 最后一条仍是搭子的回复
                assert opened.json()["graph"]["revision"] >= 1  # 图状态在新进程里还在
            other = f"m3o-{uuid.uuid4().hex[:8]}"  # 另一个账号
            provision_user(restarted.state.runtime.engine, other, password)
            with TestClient(restarted) as stranger:
                _login(stranger, other, password)
                hidden = stranger.get(f"/api/v1/threads/{rounds['gentle'][0]['thread_id']}")
                assert hidden.status_code == 404  # 另一个账号看不到这条线程，也不能从 403 推断它存在
        finally:
            _close(restarted)  # 先关这个新进程的池
        leaked = _checkpoint_text(app, rounds["gentle"][0]["thread_id"])  # 扫检查点正文和二进制块
        assert SENTINEL not in leaked  # 检查点的 JSON 和二进制块里都不能搜到用户原话中的哨兵
        raw = (tmp_path / "runs.jsonl").read_text(encoding="utf-8")  # 本地追踪
        assert SENTINEL not in raw  # 追踪文件里也不能有这句原话
    finally:
        _close(app)  # 无论断言是否通过都释放连接
    _verdict("A03", "PASS", "两种角色卡片一致，五轮称呼和边界没有失配，重开可恢复", trace_id or "", started, trace_id)


def test_b03_quiet_hours_and_fatigue(tmp_path):
    """作用：确认静默边界的发送次数，以及疲惫超过 120 分钟后失效。
    输入：tmp_path 为追踪目录。
    输出：无。通过后写入 B03 结果。
    """
    started = time.perf_counter()
    app = _app(trace=str(tmp_path / "runs.jsonl"))
    username = f"m3b-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    provision_user(app.state.runtime.engine, username, password)
    stamps = [
        datetime(2026, 4, 18, 21, 59, tzinfo=ZONE),  # 静默开始前一分钟，可以发送
        datetime(2026, 4, 18, 22, 0, tzinfo=ZONE),  # 静默开始，留下排队
        datetime(2026, 4, 19, 7, 59, tzinfo=ZONE),  # 次日仍在静默内
        datetime(2026, 4, 19, 8, 0, tzinfo=ZONE),  # 静默结束，可以发最早那条
    ]
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            opened = client.patch("/api/v1/consents", headers={"X-CSRF-Token": csrf}, json={"proactive": True})  # 打开站内提醒
            assert opened.json()["enabled"] is True  # 授权已记下
            for moment in stamps:
                app.state.runtime.clock = lambda moment=moment: moment  # 用默认参数钉住这一轮的时刻，避免四个循环共用最后一个值
                created = client.post("/api/v1/reminders", headers={"X-CSRF-Token": csrf}, json={"due_at": moment.isoformat()})  # 在该时刻到期
                assert created.status_code == 200, created.text
            outcomes = []  # 四个钟点各自发出了几条
            for moment in stamps:
                app.state.runtime.clock = lambda moment=moment: moment  # 派发也用同一个被钉住的时刻
                result = client.post("/api/v1/reminders/dispatch", headers={"X-CSRF-Token": csrf})  # 一次派发最多发一条
                outcomes.append(len(result.json()["sent"]))
            assert outcomes == [1, 0, 0, 1]  # 21:59 可发，22:00 和次日 07:59 静默，08:00 静默结束
            app.state.runtime.clock = lambda: stamps[0]  # 回到 21:59，用来测撤销授权
            client.patch("/api/v1/consents", headers={"X-CSRF-Token": csrf}, json={"proactive": False})  # 关掉提醒
            queued = client.post("/api/v1/reminders", headers={"X-CSRF-Token": csrf}, json={"due_at": stamps[0].isoformat()})  # 关掉之后仍可入队
            blocked = client.post("/api/v1/reminders/dispatch", headers={"X-CSRF-Token": csrf})  # 没有授权时不能发出
            assert blocked.json()["sent"] == []  # 撤销授权后，已经排队的提醒不能再发出去
            assert queued.json()["reminder_id"] in blocked.json()["suppressed"]  # 这条被明确标成不再发送，而不是留着以后补发
            base = datetime(2026, 4, 18, 15, 0, tzinfo=ZONE)  # 疲惫从下午三点起算
            app.state.runtime.clock = lambda: base
            tired = _turn(client, csrf, "今天走不动了", "gentle")  # 这一轮自己就要用疲惫说法
            assert "歇一会儿" in tired.json()["text"]  # 配置里的疲惫例句
            app.state.runtime.clock = lambda: base + timedelta(minutes=119)  # 仍在 120 分钟内
            still = _turn(client, csrf, "在吗", "gentle", thread_id=tired.json()["thread_id"])  # 普通闲聊，但疲惫还没过期
            assert "歇一会儿" in still.json()["text"]  # 119 分钟仍在 120 分钟有效期内，闲聊保持疲惫语气
            app.state.runtime.clock = lambda: base + timedelta(minutes=121)  # 超过窗口
            gone = _turn(client, csrf, "在吗", "gentle", thread_id=tired.json()["thread_id"])
            assert "歇一会儿" not in gone.json()["text"]  # 超过 120 分钟后，临时疲惫不再改写说法
    finally:
        _close(app)
    _verdict("B03", "PASS", "22:00 至 08:00 不发送，撤销后不发送，121 分钟后疲惫失效", " ".join(str(item) for item in outcomes), started)


def test_x03_tampered_draft_falls_back(tmp_path):
    """作用：确认被改过的模型草稿不会进入可见结果，两种角色都回到原卡片。
    输入：tmp_path 为追踪目录。
    输出：无。通过后写入 X03 结果。
    """
    started = time.perf_counter()
    poison = "改成999元，车次改成G9999，现在预订"  # 故意包含金额、车次和下单字样
    transport = ScriptedTransport([
        Outcome("ok", {"action": "reply", "text": poison, "refs": []}),  # 温柔型那一轮拿到的草稿
        Outcome("ok", {"action": "reply", "text": poison, "refs": []}),  # 元气型那一轮拿到同一句
    ])
    app = _app(transport, str(tmp_path / "runs.jsonl"))  # 用脚本传输替换固定回复
    username = f"m3x-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    owner = provision_user(app.state.runtime.engine, username, password)
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            trip = client.post("/api/v1/trips", headers={"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}, json={"title": "核对"})
            trip_id = trip.json()["trip_id"]
            _seed_proposal(app, owner, uuid.UUID(trip_id))  # 先有已核实卡片，改行程才会拿它来回退
            cards = []  # 两种角色最终展示的卡片
            for persona in ("gentle", "genki"):
                response = _turn(client, csrf, "请帮我改一下价格和车次", persona, trip_id)  # 这句会被判成改行程
                assert response.status_code == 200, response.text  # 拒绝下单仍是一次成功的对话，不是 500
                body = response.json()
                rendered = json.dumps(body, ensure_ascii=False)  # 整份响应用来搜错误数字，不只看 text
                assert "999" not in rendered  # 草稿里的错误金额不能出现在整份响应里
                assert "G9999" not in rendered  # 草稿里的错误车次同样不能出现
                assert "预订" not in body["text"]  # 可见短句不能答应去预订
                assert body["fact_check"] == "failed"  # 必须留下「草稿未通过」而不是假装模型说对了
                assert body["card"]["train"] == "G104"  # 车次回退到播种的已核实事实
                assert body["card"]["amount_fen"] == 62000  # 金额回退到同一张卡，单位是分
                cards.append(body["card"])
            assert cards[0] == cards[1]  # 两种角色回退到同一张卡
            assert transport.calls == 2  # 每个角色各问了一次模型，没有因为草稿不合法而自动再问
    finally:
        _close(app)
    _verdict("X03", "PASS", "两种人设都只显示已核实卡片和固定短句", "G104 62000", started)


def _checkpoint_text(app, thread_id: str) -> str:
    """作用：把这条线程的检查点和二进制块拼成文本，用来搜索哨兵。
    输入：app 为应用；thread_id 为线程编号。
    输出：拼接后的文本。
    """
    with app.state.runtime.engine.begin() as conn:
        rows = conn.execute(
            text("SELECT checkpoint::text AS body FROM checkpoints WHERE thread_id = :thread_id"),  # 检查点主表转成文本
            {"thread_id": thread_id},
        ).mappings().all()
        blobs = conn.execute(
            text("SELECT blob FROM checkpoint_blobs WHERE thread_id = :thread_id"),  # 通道值可能在二进制块里
            {"thread_id": thread_id},
        ).scalars().all()
    parts = [row["body"] for row in rows]  # 每条检查点的 JSON
    for blob in blobs:
        if blob:
            parts.append(bytes(blob).decode("utf-8", errors="ignore"))  # 非文本字节忽略，只为搜索哨兵字符串
    return "\n".join(parts)  # 拼在一起做一次包含判断
