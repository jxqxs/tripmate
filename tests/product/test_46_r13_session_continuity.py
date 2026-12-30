"""R13 会话记忆与多轮任务连续性验收。

覆盖四个已发现问题与统一上下文/工作记忆/动作协议/摘要的核心约束：
1. 草案阶段查火车自动继承已经说过的目的地，不再重复追问目的地；
2. 查到火车后能选中车次，先生成待确认提案，确认后才写入草案，且明确不代表已购票；
3. 选酒店不再重复触发酒店搜索，确认后记录住宿；
4. 附近推荐缺少范围时先追问，回答后按范围推荐，问“还有吗”继续分页而不是机械重复；
5. 工作记忆按任务隔离、CAS 版本防旧快照覆盖、草案确认成正式旅行后迁移；
6. 模型只能提议动作和参数，伪造候选 ID 被服务端拒绝；过期价格先核验再写提案；
7. 模型历史窗口默认 12 条、按需扩到 20 条；超过 10 轮生成结构化摘要，摘要失败不推进 covered_seq；
8. 删除偏好后摘要中的旧值引用同步失效。
"""
import json  # 验收结果写成 JSON
import os  # 复制环境并设置 fixture 阶段
import time  # 记录耗时
import uuid  # 账号、线程与幂等键
from datetime import datetime  # 冻结业务时钟
from unittest.mock import patch  # 替换供应商查询，不访问真实服务
from zoneinfo import ZoneInfo  # 业务时间按上海时区

from fastapi.testclient import TestClient  # 通过应用接口验收
from sqlalchemy import text  # 读取摘要事实

from app.core.settings import ROOT  # 验收结果目录
from app.main import create_app  # 创建 fixture 应用
from app.services.accounts import provision_user  # 建测试账号

ARTIFACTS = ROOT / "var" / "test-artifacts" / "r13"
ZONE = ZoneInfo("Asia/Shanghai")
FROZEN = datetime(2026, 12, 18, 10, 0, tzinfo=ZONE)


def _verdict(case_id: str, status: str, expected: str, actual: str, started: float) -> None:
    """作用：写入一条 R13 验收结果，不覆盖其他模块产物。
    输入：用例编号、状态、预期、实际和起始时刻。
    输出：无。
    """
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    payload = {
        "module": "R13",
        "case_id": case_id,
        "profile": "fixture",
        "commit": "none",
        "config_digest": "r13",
        "fixture_version": "tm-5.0.0",
        "prompt_version": "tm-5.0.0",
        "model": "none",
        "status": status,
        "expected": expected,
        "actual": actual,
        "trace_id": None,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _env() -> dict[str, str]:
    """作用：组装 R13 fixture 环境，打开手账阶段的对话覆盖逻辑。
    输入：无。
    输出：环境变量字典。
    """
    env = dict(os.environ)
    env["TM_STAGE"] = "M10"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _app():
    """作用：创建 R13 fixture 应用并冻结业务时钟。
    输入：无。
    输出：FastAPI 应用。
    """
    app = create_app(env=_env(), use_dotenv=False)
    app.state.runtime.clock = lambda: FROZEN
    return app


def _close(app) -> None:
    """作用：释放检查点连接池和数据库连接。
    输入：app。
    输出：无。
    """
    app.state.runtime.pool.close()
    app.state.runtime.engine.dispose()


def _login(client: TestClient, username: str, password: str) -> str:
    """作用：登录并取 CSRF。
    输入：client、用户名、口令。
    输出：CSRF 原文。
    """
    response = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _owner(app, username: str) -> uuid.UUID:
    """作用：按用户名查用户编号。
    输入：app、username。
    输出：用户 UUID。
    """
    with app.state.runtime.engine.connect() as conn:
        return conn.execute(text("SELECT id FROM app.user_credentials(:username)"), {"username": username}).scalar_one()


def _turn(client: TestClient, csrf: str, text_value: str, thread_id=None, key=None):
    """作用：发一轮对话并带幂等键。
    输入：client、csrf、原话、可选线程编号和幂等键。
    输出：响应对象。
    """
    body = {"text": text_value, "persona": "gentle"}
    if thread_id:
        body["thread_id"] = thread_id
    return client.post(
        "/api/v1/turns",
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex},
        json=body,
    )


class _FakeGateway:
    """代替途牛/高德网关返回固定候选，不访问真实供应商。"""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.valid_until = "2026-12-18T12:00:00+08:00"
        self.train_items = [
            {
                "train_no": "G41",
                "from_station": "青禾站",
                "to_station": "杭州站",
                "depart_at": "08:00",
                "arrive_at": "09:10",
                "lowest_price_fen": 12000,
                "price_scope": "list_lowest",
                "seat_stock": None,
            },
            {
                "train_no": "G42",
                "from_station": "青禾站",
                "to_station": "杭州站",
                "depart_at": "10:00",
                "arrive_at": "11:10",
                "lowest_price_fen": 15000,
                "price_scope": "list_lowest",
                "seat_stock": None,
            },
        ]
        self.hotel_items = [
            {
                "hotel_id": "h1",
                "name": "青禾客栈",
                "nights": 1,
                "rooms": 1,
                "total_fen": 32000,
                "start_price_fen": 32000,
                "price_scope": "stay_total",
            },
            {
                "hotel_id": "h2",
                "name": "湖畔民宿",
                "nights": 1,
                "rooms": 1,
                "total_fen": 45000,
                "start_price_fen": 45000,
                "price_scope": "stay_total",
            },
        ]

    def __call__(self, runtime, owner_id, payload, idem_key):
        operation = str(payload.get("operation") or "")
        params = dict(payload.get("params") or {})
        self.calls.append((operation, params))
        if operation == "train":
            return {
                "status": "ok",
                "query_scope": params,
                "items": [dict(item) for item in self.train_items],
                "warnings": ["fixture_data"],
                "observed_at": "2026-12-18T10:00:00+08:00",
                "valid_until": self.valid_until,
                "source_ref": "fake://train",
            }
        if operation == "hotel":
            return {
                "status": "ok",
                "query_scope": params,
                "items": [dict(item) for item in self.hotel_items],
                "warnings": ["fixture_data"],
                "observed_at": "2026-12-18T10:00:00+08:00",
                "valid_until": self.valid_until,
                "source_ref": "fake://hotel",
            }
        raise AssertionError(f"unexpected operation: {operation}")


def _new_user(app, prefix: str) -> tuple[str, str]:
    """作用：创建本轮专用账号。
    输入：app、前缀。
    输出：(用户名, 口令)。
    """
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    password = "jia-pass"
    provision_user(app.state.runtime.engine, username, password)
    return username, password


def _draft_thread(client: TestClient, csrf: str) -> tuple[str, str]:
    """作用：开一条新线程并生成杭州两日草案。
    输入：client、csrf。
    输出：(thread_id, draft_id)。
    """
    first = _turn(client, csrf, "我想去杭州玩两天，12月19日出发，2个人，预算2000元")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body.get("action") == "trip.draft", body
    draft = body.get("trip_draft") or {}
    assert draft.get("city") == "杭州", draft
    return body["thread_id"], draft["draft_id"]


def test_r13_defect4_train_query_inherits_draft_destination():
    """作用：草案里只问“从青禾市出发的火车票”时，自动继承草案目的地杭州，不再问目的地。
    输入：无。
    输出：无。通过后写入结果。
    """
    started = time.perf_counter()
    app = _app()
    gateway = _FakeGateway()
    username, password = _new_user(app, "r13d4")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, _draft_id = _draft_thread(client, csrf)
            with patch("app.tools.gateway.lookup", side_effect=gateway):
                reply = _turn(client, csrf, "从青禾市出发的火车票", thread_id)
            assert reply.status_code == 200, reply.text
            body = reply.json()
            assert body.get("action") == "train.query", body
            assert "G41" in body.get("text", ""), body
            assert body["train"]["to"] == "杭州", body["train"]
            assert gateway.calls and gateway.calls[0][0] == "train", gateway.calls
            params = gateway.calls[0][1]
            assert params.get("arrivalCityName") == "杭州", params
            assert params.get("departureDate") == "2026-12-19", params
        _verdict("D4", "PASS", "草案查火车继承目的地", "只问出发地即可查到去杭州的车次", started)
    finally:
        _close(app)


def test_r13_defect1_train_selection_proposal_and_confirm():
    """作用：查到火车后选择第 1 班，先生成待确认提案，确认后才写入草案并保留车次时间。
    输入：无。
    输出：无。通过后写入结果。
    """
    started = time.perf_counter()
    app = _app()
    gateway = _FakeGateway()
    username, password = _new_user(app, "r13d1")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, draft_id = _draft_thread(client, csrf)
            with patch("app.tools.gateway.lookup", side_effect=gateway):
                queried = _turn(client, csrf, "从青禾市出发的火车票", thread_id)
                assert queried.json().get("action") == "train.query", queried.text
                selected = _turn(client, csrf, "我选第1班", thread_id)
                assert selected.status_code == 200, selected.text
                proposal = selected.json()
                assert proposal.get("action") == "plan.propose", proposal
                assert "待确认" in proposal.get("text", ""), proposal
                assert "不代表已购票或已预订" in proposal.get("text", ""), proposal
                before = client.get(f"/api/v1/trips/drafts/{draft_id}")
                assert before.status_code == 200, before.text
                assert before.json().get("activities") == [], before.json()  # 确认前草案不被改动
                confirmed = _turn(client, csrf, "确认", thread_id)
                assert confirmed.status_code == 200, confirmed.text
                result = confirmed.json()
                assert result.get("action") == "trip.draft", result
                assert "不代表已购票或已预订" in result.get("text", ""), result
            draft = client.get(f"/api/v1/trips/drafts/{draft_id}").json()
            activities = draft.get("activities") or []
            assert len(activities) == 1, draft
            train_act = activities[0]
            assert "G41" in str(train_act.get("name")), train_act
            assert train_act.get("start") == "08:00", train_act
            assert train_act.get("end") == "09:10", train_act
            assert len(gateway.calls) == 1, gateway.calls  # 选择与确认都不重复查询
        _verdict("D1", "PASS", "选中的车次经确认进入草案", "先生成待确认提案，确认后写入草案且保留到站时间", started)
    finally:
        _close(app)


def test_r13_defect2_hotel_selection_does_not_requery():
    """作用：说“我选某家酒店”时记录选择并进入待确认，不重复弹出酒店推荐。
    输入：无。
    输出：无。通过后写入结果。
    """
    started = time.perf_counter()
    app = _app()
    gateway = _FakeGateway()
    username, password = _new_user(app, "r13d2")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, draft_id = _draft_thread(client, csrf)
            with patch("app.tools.gateway.lookup", side_effect=gateway):
                queried = _turn(client, csrf, "查一下杭州的酒店", thread_id)
                assert queried.status_code == 200, queried.text
                assert queried.json().get("action") == "hotel.query", queried.text
                assert "青禾客栈" in queried.json().get("text", ""), queried.text
                selected = _turn(client, csrf, "我选青禾客栈", thread_id)
                assert selected.status_code == 200, selected.text
                result = selected.json()
                assert result.get("action") == "plan.propose", result
                assert "查到的酒店" not in result.get("text", ""), result  # 不再重复推荐列表
                assert "不代表已购票或已预订" in result.get("text", ""), result
                assert len([call for call in gateway.calls if call[0] == "hotel"]) == 1, gateway.calls
                confirmed = _turn(client, csrf, "确认", thread_id)
                assert confirmed.status_code == 200, confirmed.text
                assert confirmed.json().get("action") == "trip.draft", confirmed.text
            draft = client.get(f"/api/v1/trips/drafts/{draft_id}").json()
            names = [item.get("name") for item in draft.get("activities") or []]
            assert names == ["青禾客栈"], names
        _verdict("D2", "PASS", "选择酒店进入待确认并落草案", "未重复查询酒店，确认后草案记录青禾客栈", started)
    finally:
        _close(app)


def test_r13_defect3_nearby_clarifies_range_and_paginates():
    """作用：附近推荐先追问范围，回答范围后推荐，并能用“还有吗”继续分页和改条件。
    输入：无。
    输出：无。通过后写入结果。
    """
    started = time.perf_counter()
    app = _app()
    username, password = _new_user(app, "r13d3")
    try:
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            thread_id, _draft_id = _draft_thread(client, csrf)
            asked = _turn(client, csrf, "推荐附近的景点", thread_id)
            assert asked.status_code == 200, asked.text
            first = asked.json()
            assert first.get("action") == "nearby.ask", first
            assert first.get("ask") == "ask:nearby_range", first
            assert "范围" in first.get("text", ""), first
            answered = _turn(client, csrf, "西湖附近500米内", thread_id)
            assert answered.status_code == 200, answered.text
            recommended = answered.json()
            assert recommended.get("action") == "nearby.recommend", recommended
            assert "500" in recommended.get("text", ""), recommended
            batch1 = recommended.get("suggestions") or []
            assert len(batch1) == 3, recommended
            query_id = (recommended.get("nearby") or {}).get("query_id")
            seen = {item["name"] for item in batch1}
            batch2_resp = _turn(client, csrf, "还有吗", thread_id)
            assert batch2_resp.status_code == 200, batch2_resp.text
            batch2_body = batch2_resp.json()
            assert batch2_body.get("action") == "nearby.more", batch2_body
            batch2 = batch2_body.get("suggestions") or []
            assert len(batch2) == 3, batch2_body
            assert not ({item["name"] for item in batch2} & seen), batch2  # 续推不重复
            seen |= {item["name"] for item in batch2}
            batch3 = _turn(client, csrf, "还有吗", thread_id).json()
            assert batch3.get("action") == "nearby.more", batch3
            batch3_items = batch3.get("suggestions") or []
            assert len(batch3_items) == 2, batch3
            assert not ({item["name"] for item in batch3_items} & seen), batch3
            seen |= {item["name"] for item in batch3_items}
            exhausted = _turn(client, csrf, "还有吗", thread_id).json()
            assert exhausted.get("action") == "chat", exhausted
            assert "没有更多" in exhausted.get("text", ""), exhausted
            # 条件变化后旧候选失效，重新生成查询并重置分页
            changed = _turn(client, csrf, "换成美食", thread_id).json()
            assert changed.get("action") == "nearby.recommend", changed
            new_query = (changed.get("nearby") or {}).get("query_id")
            assert new_query and new_query != query_id, changed
            assert len(changed.get("suggestions") or []) == 3, changed
        _verdict("D3", "PASS", "附近推荐先问范围、续推分页、改条件失效旧候选", "先追问范围，回答后按 3+3+2 分页，问完提示没有更多，换类别生成新查询", started)
    finally:
        _close(app)


def test_r13_working_memory_isolation_cas_and_migration():
    """作用：工作记忆按线程/旅行隔离，CAS 拒绝旧快照，草案确认后迁移到正式旅行范围。
    输入：无。
    输出：无。通过后写入结果。
    """
    started = time.perf_counter()
    app = _app()
    username, password = _new_user(app, "r13wm")
    try:
        runtime = app.state.runtime
        owner = _owner(app, username)
        from app.services.context_manager import ContextManager, write_working_for_tests

        thread_a = str(uuid.uuid4())
        thread_b = str(uuid.uuid4())
        ctx = ContextManager.load(runtime, owner, thread_id=thread_a, spoken="你好")
        train_task = {
            "query_id": "q-a",
            "conditions": {"params": {"departureCityName": "青禾", "arrivalCityName": "杭州", "departureDate": "2026-12-19"}},
            "candidates": [{"candidate_id": "train:2026-12-19:青禾:杭州:G41", "train_no": "G41"}],
            "display_order": ["train:2026-12-19:青禾:杭州:G41"],
            "displayed_ids": ["train:2026-12-19:青禾:杭州:G41"],
            "selected_ids": [],
            "cursor": 1,
            "valid_until": "2026-12-18T12:00:00+08:00",
        }
        saved = ctx.save_task("train_search", train_task)
        assert saved and saved.get("version") == 1, saved
        stale = ctx.save_task("train_search", {**train_task, "query_id": "q-stale"}, expected_version=0)
        assert stale is None  # 旧快照不能覆盖新任务状态
        hotel_task = {
            "query_id": "q-h",
            "conditions": {"params": {"cityName": "杭州", "checkIn": "2026-12-19", "checkOut": "2026-12-20"}},
            "candidates": [{"candidate_id": "hotel:杭州:2026-12-19:2026-12-20:h1", "name": "青禾客栈"}],
            "display_order": ["hotel:杭州:2026-12-19:2026-12-20:h1"],
            "displayed_ids": ["hotel:杭州:2026-12-19:2026-12-20:h1"],
        }
        assert ctx.save_task("hotel_search", hotel_task) is not None
        reloaded = ContextManager.load(runtime, owner, thread_id=thread_a, spoken="看看")
        assert reloaded.task("train_search").get("query_id") == "q-a"  # 新增其他任务不影响原任务
        assert reloaded.task("hotel_search") is not None
        assert reloaded.active_task == "hotel_search"
        other = ContextManager.load(runtime, owner, thread_id=thread_b, spoken="看看")
        assert other.task("train_search") is None and other.task("hotel_search") is None  # 线程隔离
        # TTL 过期的任务读取时被清理
        expired_thread = str(uuid.uuid4())
        write_working_for_tests(
            runtime,
            owner,
            expired_thread,
            "draft",
            {
                "active_task": "train_search",
                "tasks": {
                    "train_search": {
                        "task": "train_search",
                        "query_id": "q-old",
                        "candidates": [],
                        "display_order": [],
                        "displayed_ids": [],
                        "selected_ids": [],
                        "version": 1,
                        "expires_at": datetime(2026, 12, 18, 9, 0, tzinfo=ZONE).timestamp(),
                    }
                },
                "pending_actions": {},
                "version": 1,
            },
        )
        expired = ContextManager.load(runtime, owner, thread_id=expired_thread, spoken="看看")
        assert expired.task("train_search") is None, expired.tasks
        # 草案确认成正式旅行后迁移工作记忆
        trip_uuid = uuid.uuid4()
        migrated = ContextManager.migrate_draft_tasks(runtime, owner, thread_a, trip_uuid)
        assert migrated >= 1, migrated
        moved = ContextManager.load(runtime, owner, thread_id=thread_a, trip_id=str(trip_uuid), spoken="看看")
        assert moved.task("train_search") is not None, moved.tasks
        assert moved.task("train_search").get("migrated_from") == f"draft:{thread_a}"
        assert moved.task("hotel_search") is not None, moved.tasks
        _verdict("WM", "PASS", "工作记忆隔离、CAS、过期清理与草案迁移", f"CAS 拒绝旧版本，其他线程不可见，过期清理，迁移 {migrated} 个任务", started)
    finally:
        _close(app)


def test_r13_action_protocol_rejects_forged_id_and_rechecks_expired_fare():
    """作用：模型只能提议动作；伪造候选 ID 被服务端拒绝，过期票价先重新核验再生成提案。
    输入：无。
    输出：无。通过后写入结果。
    """
    started = time.perf_counter()
    app = _app()
    gateway = _FakeGateway()
    username, password = _new_user(app, "r13act")
    try:
        runtime = app.state.runtime
        owner = _owner(app, username)
        from app.services.action_resolver import handle_action
        from app.services.context_manager import ContextManager

        thread_id = str(uuid.uuid4())
        with patch("app.tools.gateway.lookup", side_effect=gateway):
            ctx = ContextManager.load(runtime, owner, thread_id=thread_id, spoken="查火车")
            ctx.save_task(
                "train_search",
                {
                    "query_id": "q-t1",
                    "conditions": {"params": {"departureCityName": "青禾", "arrivalCityName": "杭州", "departureDate": "2026-12-19"}},
                    "candidates": [
                        {"candidate_id": "train:2026-12-19:青禾:杭州:G41", "train_no": "G41", "from_station": "青禾站", "to_station": "杭州站", "depart_at": "08:00", "arrive_at": "09:10", "lowest_price_fen": 12000},
                        {"candidate_id": "train:2026-12-19:青禾:杭州:G42", "train_no": "G42", "from_station": "青禾站", "to_station": "杭州站", "depart_at": "10:00", "arrive_at": "11:10", "lowest_price_fen": 15000},
                    ],
                    "display_order": ["train:2026-12-19:青禾:杭州:G41", "train:2026-12-19:青禾:杭州:G42"],
                    "displayed_ids": ["train:2026-12-19:青禾:杭州:G41", "train:2026-12-19:青禾:杭州:G42"],
                    "valid_until": "2026-12-18T12:00:00+08:00",
                },
            )
            forged = handle_action(
                runtime,
                ctx,
                "选那个",
                "k-forged",
                model_hint={"action": "select", "task": "train_search", "candidate_id": "forged-id-999"},
            )
            assert forged.get("action") == "ask", forged
            assert ctx.pending_selection is None, ctx.pending_selection  # 伪造 ID 没有产生待确认提案
            # 把候选有效期改成已经过期，再选择第 2 班：必须先重新查询核验
            task = ctx.task("train_search")
            expired_task = {**task, "valid_until": "2026-12-18T09:00:00+08:00"}
            ctx.save_task("train_search", expired_task, expected_version=task.get("version"))
            ctx = ContextManager.load(runtime, owner, thread_id=thread_id, spoken="我选第2个")
            fresh = handle_action(runtime, ctx, "我选第2个", "k-fresh")
            assert fresh.get("action") == "plan.propose", fresh
            assert len(gateway.calls) == 1 and gateway.calls[0][0] == "train", gateway.calls
            refreshed = ctx.task("train_search")
            assert refreshed.get("valid_until") == "2026-12-18T12:00:00+08:00", refreshed
            assert "G42" in fresh.get("text", ""), fresh
            # 核验后候选消失时拒绝写提案
            gateway.train_items = [item for item in gateway.train_items if item["train_no"] == "G41"]
            task2 = refreshed
            lost_task = {**task2, "valid_until": "2026-12-18T09:00:00+08:00"}
            ctx.save_task("train_search", lost_task, expected_version=task2.get("version"))
            ctx = ContextManager.load(runtime, owner, thread_id=thread_id, spoken="我选第2个")
            missing = handle_action(runtime, ctx, "我选第2个", "k-lost")
            assert missing.get("action") == "ask", missing
            assert "候" in missing.get("text", "") or "重新" in missing.get("text", ""), missing
        _verdict("ACT", "PASS", "拒绝伪造候选 ID，过期票价先核验", "伪造 ID 被要求澄清；过期后重新查询核验，候选消失时不写提案", started)
    finally:
        _close(app)


def test_r13_context_window_incremental_summary_and_failure_guard():
    """作用：验证 12/20 条窗口、超过 10 轮生成结构化摘要、失败不推进 covered_seq、偏好删除同步失效。
    输入：无。
    输出：无。通过后写入结果。
    """
    started = time.perf_counter()
    app = _app()
    username, password = _new_user(app, "r13sum")
    try:
        runtime = app.state.runtime
        owner = _owner(app, username)
        from app.services import context_manager as cm
        from app.services.trips import bind_user

        thread_id = None
        with TestClient(app) as client:
            csrf = _login(client, username, password)
            # 前 10 轮在摘要失败注入下运行：失败不能推进 covered_seq
            real_build = cm.build_structured_payload

            def broken_build(*args, **kwargs):
                raise RuntimeError("summary failed")

            with patch.object(cm, "build_structured_payload", side_effect=broken_build):
                utterances = [
                    "你好 1",
                    "不想去人太多的景点",
                    "我喜欢安静的住宿",
                    "想去看看博物馆",
                    "还有预算控制一下",
                    "先不考虑太远的地方",
                    "再聊聊行程",
                    "明天再说",
                    "再问问附近有什么",
                    "预算还没想好",
                    "你好 11",
                ]
                for index, text_value in enumerate(utterances):
                    response = _turn(client, csrf, text_value, thread_id)
                    assert response.status_code == 200, response.text
                    if thread_id is None:
                        thread_id = response.json()["thread_id"]
            with runtime.engine.begin() as conn:
                bind_user(conn, owner, runtime.environment)
                rows = conn.execute(
                    text("SELECT covered_seq, payload FROM app.summaries WHERE environment = :env AND thread_id = :tid AND kind = 'structured'"),
                    {"env": runtime.environment, "tid": thread_id},
                ).mappings().all()
            assert rows == [], rows  # 摘要失败没有写入或推进 covered_seq
            generated = cm.maybe_update_summary(runtime, owner, thread_id)
            assert generated and generated.get("covered_seq"), generated
            assert generated["covered_seq"] < 23, generated  # 最近 12 条原始消息仍保留在窗口里
            for key in ("background", "temporary_preferences", "unfinished", "exclusions", "source_seqs"):
                assert key in generated, generated
            assert any("安静" in item.get("text", "") for item in generated["temporary_preferences"]), generated
            assert any("不想去人太多" in item.get("text", "") for item in generated["exclusions"]), generated
            assert generated["source_seqs"], generated
            # 默认窗口 12 条，提到“刚才那个”动态扩展到 20 条
            default_memory = cm.ContextManager.thread_memory(runtime, owner, thread_id, spoken="你好")
            assert len(default_memory["messages"]) == 12, len(default_memory["messages"])
            expanded = cm.ContextManager.thread_memory(runtime, owner, thread_id, spoken="刚才那个第二家")
            assert len(expanded["messages"]) == 20, len(expanded["messages"])
            assert expanded["summary"] is not None, expanded
            assert cm.history_limit_for("你好") == 12
            assert cm.history_limit_for("还是第一家吧") == 20
            # 前端历史翻页不受结构化摘要影响，仍只看 fold 摘要
            restored = client.get(f"/api/v1/threads/{thread_id}")
            assert restored.status_code == 200, restored.text
            assert len(restored.json()["messages"]) == 12, len(restored.json()["messages"])  # 11 轮折叠后剩最近 6 轮
            # 删除偏好后摘要里的旧值引用同步失效
            updated_rows = cm.ContextManager.invalidate_summary_values(runtime, owner, ["安静"])
            assert updated_rows >= 1, updated_rows
            with runtime.engine.connect() as conn:
                bind_user(conn, owner, runtime.environment)
                latest = conn.execute(
                    text(
                        """
                        SELECT payload FROM app.summaries
                        WHERE environment = :env AND thread_id = :tid AND kind = 'structured'
                        ORDER BY rev DESC LIMIT 1
                        """
                    ),
                    {"env": runtime.environment, "tid": thread_id},
                ).mappings().first()
            latest_payload = cm._load_json_payload(latest["payload"])
            assert all("安静的住宿" not in item.get("text", "") for item in latest_payload.get("temporary_preferences") or []), latest_payload
            assert "安静" in latest_payload.get("invalidated_values", []), latest_payload
        _verdict("SUM", "PASS", "12/20 条窗口、增量摘要和失败保护", "摘要失败不推进 covered_seq，成功后生成结构化摘要，扩窗 20 条，前端翻页不变，撤销旧值同步失效", started)
    finally:
        _close(app)
