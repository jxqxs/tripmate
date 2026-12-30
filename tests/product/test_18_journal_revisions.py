"""M11 R2 剩余项：空账号建行程、别名改期、改稿定位、记录投影和双卡。原句来自复测表。"""
import os
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi.testclient import TestClient

from app.ai.transport import FixtureTransport
from app.journal.book import companion_route, local_plan
from app.main import create_app
from app.services.accounts import provision_user

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / "document" / ".env", override=False)
ZONE = ZoneInfo("Asia/Shanghai")
CLOCK = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)

S02 = "我想在上海玩两天，昨天和今天，两个人，预算一共1200元。昨天安排苏州河，今天下午逛旧书店，18点去外滩看夜景。"
S04 = "把外滩改到晚上七点。"
S06 = "今晚江边看夜景那一站，往后挪一个钟头。"
S08 = "昨天我在苏州河边走了很久，桥下的水一晃一晃。帮我记进这次旅行的手账素材。"
S09 = "今天在旧书店翻到一张旧车票，站名已经看不清了。这件事也收进手账。"
S11 = "把这两天做成一本手账，昨天和今天各一页，先用纸张风格，不用生成背景。"
P01 = "把外滩滨江夜景漫步改到19:00。"
P03 = "六点那场看夜景的，能不能往后顺一个半小时？"
P04 = "今晚最后一个游览项目推迟半小时。"
P06 = "外滩那站改晚一点。"
P07 = "把外滩改到七点。"
P09 = "把东方明珠那站推迟一小时。"
J06 = "把第九页改得更温柔些。"
M01 = "外滩挪到晚上七点。还有，手账第二页写短一点，把车票留着。"
M03 = "行程先不改，手账用新的。"
NOTE = "武康路有一扇蓝窗，窗台上有一盆薄荷。"


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _headers(csrf: str, key: str | None = None) -> dict[str, str]:
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


def _app():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    app.state.runtime.clock = lambda: CLOCK
    return app


def _login(app, username: str, password: str = "jia-pass"):
    provision_user(app.state.runtime.engine, username, password)
    client = TestClient(app)
    session = client.post("/api/v1/sessions", json={"username": username, "password": password})
    assert session.status_code == 200, session.text
    return client, session.json()["csrf_token"]


def _turn(client, csrf: str, text: str, trip_id: str | None = None) -> dict:
    body = {"text": text, "persona": "gentle"}
    if trip_id:
        body["trip_id"] = trip_id
    turned = client.post("/api/v1/turns", headers=_headers(csrf), json=body)
    assert turned.status_code == 200, turned.text
    return turned.json()


def _sh2_plan() -> dict:
    return {
        "city": "上海",
        "party_size": 2,
        "budget_fen": 120000,
        "days": 2,
        "dates": ["2026-10-03", "2026-10-04"],
        "activities": [
            {"id": "river", "name": "苏州河", "place": "苏州河", "day": 1, "start": "10:00", "end": "12:00", "status": "visited", "locked": False, "reservation": False, "cost_slot": None},
            {"id": "book", "name": "旧书店", "place": "旧书店", "day": 2, "start": "13:30", "end": "15:00", "status": "visited", "locked": False, "reservation": False, "cost_slot": None},
            {"id": "bund", "name": "外滩滨江夜景漫步", "place": "外滩", "aliases": ["江边夜景", "江边看夜景"], "day": 2, "start": "18:00", "end": "18:30", "status": "planned", "locked": False, "reservation": False, "cost_slot": None},
            {"id": "return", "name": "锁定返程", "place": "车站", "day": 2, "start": "20:30", "end": "21:00", "status": "confirmed", "locked": True, "reservation": True, "cost_slot": None},
        ],
        "costs": [],
    }


def _seed_sh2(client, csrf: str) -> str:
    created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "上海 · 河岸漫游"})
    assert created.status_code in {200, 201}, created.text
    trip_id = created.json()["trip_id"]
    planned = client.post(f"/api/v1/trips/{trip_id}/plan", headers=_headers(csrf), json={"plan": _sh2_plan()})
    assert planned.status_code == 200, planned.text
    return trip_id


def test_empty_account_chat_creates_draft_without_persisting_plan():
    app = _app()
    try:
        client, csrf = _login(app, f"r2e-{uuid.uuid4().hex[:8]}")
        assert client.get("/api/v1/trips").json()["trips"] == []
        body = _turn(client, csrf, S02)
        assert client.get("/api/v1/trips").json()["trips"] == []
        draft = body.get("trip_draft") or {}
        assert body.get("action") == "trip.draft"
        assert draft.get("city") == "上海"
        assert draft.get("party_size") == 2
        assert draft.get("budget_fen") == 120000
        names = [item.get("name") for item in draft.get("activities") or []]
        assert any("旧书店" in str(name) for name in names)
        bund = next(item for item in draft["activities"] if "外滩" in str(item.get("name") or "") or item.get("place") == "外滩")
        assert bund["start"] == "18:00"
        assert "确认" in str(body.get("text") or "")
        assert "我在。" not in str(body.get("text") or "")
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_empty_account_chat_asks_missing_slots_then_drafts():
    """作用：验证空白账号在对话里逐项补全城市、人数和预算后生成草案，活动不强制。
    输入：无。
    输出：无；缺字段时只追问，确认前不建正式行程。
    """
    app = _app()  # 用冻结时钟和离线传输建应用
    try:  # 结束后释放连接池
        client, csrf = _login(app, f"r2q-{uuid.uuid4().hex[:8]}")  # 登录一个没有行程的新账号
        first = client.post("/api/v1/turns", headers=_headers(csrf), json={"text": "我想去上海玩两天", "persona": "gentle"})  # 只给城市和天数
        assert first.status_code == 200, first.text  # 对话入口应正常返回
        first_body = first.json()  # 读第一轮结果
        assert first_body.get("action") == "trip.ask"  # 还缺字段时只追问
        assert "几个人" in str(first_body.get("text") or "")  # 第一问人数
        thread_id = first_body.get("thread_id")  # 后续回答挂同一条线程
        assert thread_id  # 服务端应返回线程编号
        assert client.get("/api/v1/trips").json()["trips"] == []  # 追问阶段不建正式行程
        second = client.post("/api/v1/turns", headers=_headers(csrf), json={"text": "2个人", "persona": "gentle", "thread_id": thread_id})  # 回答人数
        assert second.status_code == 200, second.text  # 第二轮应正常返回
        assert second.json().get("action") == "trip.ask"  # 还缺预算
        assert "预算" in str(second.json().get("text") or "")  # 第二问预算
        third = client.post("/api/v1/turns", headers=_headers(csrf), json={"text": "预算1200元", "persona": "gentle", "thread_id": thread_id})  # 回答预算
        assert third.status_code == 200, third.text  # 第三轮应正常返回
        body = third.json()  # 读补齐后的结果
        assert body.get("action") == "trip.draft"  # 基本字段齐全后直接给草案卡，不强制问活动
        assert "哪些地方" not in str(body.get("text") or "")  # 不再追问具体活动
        draft = body.get("trip_draft") or {}  # 取未确认草案
        assert draft.get("city") == "上海"  # 城市来自第一句
        assert draft.get("days") == 2  # 天数来自第一句
        assert draft.get("party_size") == 2  # 人数来自第二轮
        assert draft.get("budget_fen") == 120000  # 预算来自第三轮
        assert draft.get("activities") == []  # 没提活动时草案活动为空
        assert client.get("/api/v1/trips").json()["trips"] == []  # 草案阶段仍不建正式行程
        confirmed = client.post(f"/api/v1/trips/drafts/{draft['draft_id']}/confirm", headers=_headers(csrf), json={})  # 点确认后才真正创建
        assert confirmed.status_code == 200, confirmed.text  # 确认应成功
        trip_id = confirmed.json()["trip_id"]  # 拿到正式行程编号
        plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()  # 读第一版计划
        assert plan["plan"]["city"] == "上海"  # 正式计划保存了城市
        assert plan["plan"]["budget_fen"] == 120000  # 正式计划保存了预算
        assert plan["plan"]["activities"] == []  # 正式开始也可以没有活动，之后在对话里补
    finally:  # 释放数据库连接
        app.state.runtime.pool.close()  # 关闭连接池
        app.state.runtime.engine.dispose()  # 释放引擎


def test_complex_trip_sentence_understands_unknown_city_and_relative_weekend():
    """作用：验证复杂句子里的未知城市、这周末和多个字段能一次理解，日期和城市不会混进活动。
    输入：无。
    输出：无；缺的字段一次问清，草案字段正确。
    """
    app = _app()  # 用夹具传输建应用
    app.state.runtime.clock = lambda: datetime(2026, 10, 5, 9, 0, tzinfo=ZONE)  # 2026-10-05 是周一
    try:  # 释放连接
        client, csrf = _login(app, f"r2r-{uuid.uuid4().hex[:8]}")  # 新账号
        asked = client.post("/api/v1/turns", headers=_headers(csrf), json={"text": "现在几号，这周末是哪天？", "persona": "gentle"})  # 问当前时间
        assert asked.status_code == 200, asked.text  # 应正常返回
        assert "2026-10-05" in asked.json()["text"] and "2026-10-10" in asked.json()["text"]  # 用业务时钟回答
        first = client.post("/api/v1/turns", headers=_headers(csrf), json={"text": "这周末去常州玩", "persona": "gentle"})  # 未知城市加相对日期
        assert first.status_code == 200, first.text  # 应正常返回
        body = first.json()  # 第一轮结果
        assert body.get("action") == "trip.ask"  # 缺人数和预算，只追问
        assert "人" in body["text"] and "预算" in body["text"]  # 两个缺失字段一次问清
        assert "常州" not in body["text"] and "哪座城市" not in body["text"]  # 不再重头问城市
        thread_id = body["thread_id"]  # 后续挂同一条线程
        second = client.post("/api/v1/turns", headers=_headers(csrf), json={"text": "2个人，预算2000，想去恐龙园和逛古运河", "persona": "gentle", "thread_id": thread_id})  # 一句话补齐剩余字段
        assert second.status_code == 200, second.text  # 应正常返回
        drafted = second.json()  # 第二轮结果
        assert drafted.get("action") == "trip.draft"  # 字段齐全给草案
        draft = drafted.get("trip_draft") or {}  # 草案内容
        assert draft.get("city") == "常州"  # 不在常见城市表里也能识别
        assert draft.get("dates") == ["2026-10-10", "2026-10-11"]  # 这周末换成本周六周日
        assert draft.get("days") == 2 and draft.get("party_size") == 2 and draft.get("budget_fen") == 200000  # 其余字段
        names = [item["name"] for item in draft.get("activities") or []]  # 活动名
        assert names == ["恐龙园", "古运河"]  # 真实活动保留，日期和城市不混进来
    finally:  # 释放数据库连接
        app.state.runtime.pool.close()  # 关闭连接池
        app.state.runtime.engine.dispose()  # 释放引擎


def test_confirm_draft_once_returns_real_trip_and_replays():
    app = _app()
    try:
        client, csrf = _login(app, f"r2c-{uuid.uuid4().hex[:8]}")
        drafted = _turn(client, csrf, S02)
        draft_id = (drafted.get("trip_draft") or {}).get("draft_id")
        assert draft_id
        key = uuid.uuid4().hex
        first = client.post(f"/api/v1/trips/drafts/{draft_id}/confirm", headers=_headers(csrf, key), json={})
        assert first.status_code == 200, first.text
        trip_id = first.json()["trip_id"]
        second = client.post(f"/api/v1/trips/drafts/{draft_id}/confirm", headers=_headers(csrf, key), json={})
        assert second.status_code == 200, second.text
        assert second.json()["trip_id"] == trip_id
        trips = client.get("/api/v1/trips").json()["trips"]
        assert len(trips) == 1
        plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()
        names = [item["name"] for item in plan["plan"]["activities"]]
        assert "外滩滨江夜景漫步" in names
        bund = next(item for item in plan["plan"]["activities"] if item["name"] == "外滩滨江夜景漫步")
        assert bund["start"] == "18:00"
        assert bund.get("place") == "外滩"
        assert all(item.get("status") != "visited" or item["name"] != "外滩滨江夜景漫步" for item in plan["plan"]["activities"])
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_manual_draft_shares_confirm_path():
    app = _app()
    try:
        client, csrf = _login(app, f"r2m-{uuid.uuid4().hex[:8]}")
        created = client.post(
            "/api/v1/trips/drafts",
            headers=_headers(csrf),
            json={
                "city": "上海",
                "dates": ["2026-10-03", "2026-10-04"],
                "party_size": 2,
                "budget_fen": 120000,
                "activities": [
                    {"name": "苏州河", "day": 1, "start": "10:00"},
                    {"name": "旧书店", "day": 2, "start": "13:30"},
                    {"name": "外滩滨江夜景漫步", "place": "外滩", "day": 2, "start": "18:00"},
                ],
            },
        )
        assert created.status_code == 200, created.text
        assert client.get("/api/v1/trips").json()["trips"] == []
        draft_id = created.json()["draft_id"]
        confirmed = client.post(f"/api/v1/trips/drafts/{draft_id}/confirm", headers=_headers(csrf), json={})
        assert confirmed.status_code == 200, confirmed.text
        trip_id = confirmed.json()["trip_id"]
        plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()
        assert plan["plan"]["city"] == "上海"
        assert plan["plan"]["budget_fen"] == 120000
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_alias_and_relative_time_match_unique_bund():
    app = _app()
    try:
        client, csrf = _login(app, f"r2p-{uuid.uuid4().hex[:8]}")
        trip_id = _seed_sh2(client, csrf)
        full = _turn(client, csrf, P01, trip_id)
        assert full.get("action") == "plan.propose"
        assert (full.get("proposal") or {}).get("summary")
        alias = _turn(client, csrf, S04, trip_id)
        assert alias.get("action") == "plan.propose"
        night = _turn(client, csrf, S06, trip_id)
        assert night.get("action") == "plan.propose"
        half = _turn(client, csrf, P03, trip_id)
        assert half.get("action") == "plan.propose"
        last = _turn(client, csrf, P04, trip_id)
        assert last.get("action") == "plan.propose"
        missing = _turn(client, csrf, P06, trip_id)
        assert missing.get("action") != "plan.propose" or (missing.get("journal") or {}).get("error") == "NO_TIME"
        assert "几点" in str(missing.get("text") or "") or "多久" in str(missing.get("text") or "")
        none = _turn(client, csrf, P09, trip_id)
        assert (none.get("journal") or {}).get("error") == "NO_ACTIVITY" or "没找到" in str(none.get("text") or "")
        plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()
        bund = next(item for item in plan["plan"]["activities"] if item["id"] == "bund")
        locked = next(item for item in plan["plan"]["activities"] if item["id"] == "return")
        assert bund["start"] == "18:00"
        assert locked["start"] == "20:30"
        assert plan["revision"] == 1
        assert "19:00" in str(alias.get("text") or "") or "19:00" in str((alias.get("proposal") or {}).get("summary") or "")
        assert "我在。" not in str(alias.get("text") or "")
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_two_bunds_ask_instead_of_picking_first():
    app = _app()
    try:
        client, csrf = _login(app, f"r2two-{uuid.uuid4().hex[:8]}")
        trip_id = _seed_sh2(client, csrf)
        plan = _sh2_plan()
        plan["activities"].insert(
            2,
            {"id": "photo", "name": "外滩建筑拍照", "place": "外滩", "day": 2, "start": "17:00", "end": "17:30", "status": "planned", "locked": False, "reservation": False, "cost_slot": None},
        )
        # 第 1 版已写入，歧义旅行另建
        created = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "上海 · 两处外滩"})
        other = created.json()["trip_id"]
        saved = client.post(f"/api/v1/trips/{other}/plan", headers=_headers(csrf), json={"plan": plan})
        assert saved.status_code == 200, saved.text
        body = _turn(client, csrf, P07, other)
        assert body.get("action") != "plan.propose" or not (body.get("proposal") or {}).get("proposal_id")
        text = str(body.get("text") or "")
        assert "拍照" in text or "哪" in text or "还是" in text
        current = client.get(f"/api/v1/trips/{other}/plan").json()
        assert current["revision"] == 1
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def _controlled_book(river_id: str, tree_id: str, ticket_id: str) -> dict:
    return {
        "book_title": "河岸漫游",
        "page_count": 2,
        "pages": [
            {
                "page_id": "p1",
                "title": "河边慢慢走",
                "layout": "solo",
                "pack": "herb",
                "refs": [river_id],
                "compose": {
                    "version": 3,
                    "pageTitle": "河边慢慢走",
                    "pack": "herb",
                    "sections": [{"id": "p1s1", "title": "河边", "content": "桥下的水一晃一晃。", "originalText": "桥下的水一晃一晃。", "layout": "letter", "photoIds": []}],
                },
            },
            {
                "page_id": "p2",
                "title": "旧书里的站名",
                "layout": "walk",
                "pack": "post",
                "refs": [tree_id, ticket_id],
                "compose": {
                    "version": 3,
                    "pageTitle": "旧书里的站名",
                    "pack": "post",
                    "sections": [
                        {"id": "p2s1", "title": "梧桐", "content": "武康路上起了风，梧桐的叶影从鞋面上掠过去。", "originalText": "武康路上起了风，梧桐的叶影从鞋面上掠过去。", "layout": "letter", "photoIds": []},
                        {"id": "p2s2", "title": "车票", "content": "在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。", "originalText": "在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。", "layout": "letter", "photoIds": []},
                    ],
                },
            },
        ],
    }


def _seed_book(client, csrf: str, trip_id: str) -> str:
    quotes = [
        ("昨天桥下的水一晃一晃。", "2026-10-03"),
        ("今天武康路上起了风，梧桐的叶影从鞋面上掠过去。", "2026-10-04"),
        ("今天在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。", "2026-10-04"),
    ]
    ids = []
    for quote, day in quotes:
        saved = client.post(
            f"/api/v1/trips/{trip_id}/journal/moments",
            headers=_headers(csrf),
            json={"text": quote, "day": day},
        )
        assert saved.status_code == 200, saved.text
        ids.append(saved.json()["items"][0]["id"])
    book = _controlled_book(*ids)
    created = client.post(
        "/api/v1/journals",
        headers=_headers(csrf),
        json={"trip_id": trip_id, "title": "河岸漫游", "original_note": "\n".join(item[0] for item in quotes), "compose": book["pages"][0]["compose"], "book": book},
    )
    assert created.status_code in {200, 201}, created.text
    return created.json()["journal_id"]


def test_latest_journal_loads_existing_book():
    app = _app()
    try:
        client, csrf = _login(app, f"r2j-{uuid.uuid4().hex[:8]}")
        trip_id = _seed_sh2(client, csrf)
        journal_id = _seed_book(client, csrf, trip_id)
        latest = client.get(f"/api/v1/trips/{trip_id}/journal")
        assert latest.status_code == 200, latest.text
        body = latest.json()
        assert body["journal_id"] == journal_id
        assert body["book"]["page_count"] == 2
        page = body["book"]["pages"][1]
        sections = page.get("sections") or page["compose"]["sections"]
        assert sections[1]["id"] == "p2s2"
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_patch_page_conflict_and_missing_page_and_empty_diff():
    app = _app()
    try:
        client, csrf = _login(app, f"r2k-{uuid.uuid4().hex[:8]}")
        trip_id = _seed_sh2(client, csrf)
        journal_id = _seed_book(client, csrf, trip_id)
        missing = _turn(client, csrf, J06, trip_id)
        assert missing.get("action") != "journal.patch" or not ((missing.get("journal") or {}).get("after"))
        assert "两页" in str(missing.get("text") or "") or "哪一页" in str(missing.get("text") or "")
        book = client.get(f"/api/v1/journals/{journal_id}").json()["book"]
        ticket_page = None
        for index, page in enumerate(book["pages"]):
            blob = str(page)
            if "旧车票" in blob:
                ticket_page = index + 1
        assert ticket_page == 2
        # 把车票挪到第三页后再问第二页，必须先提示冲突
        pages = book["pages"]
        moved = {
            "book_title": book["book_title"],
            "page_count": 3,
            "pages": [
                pages[0],
                {**pages[1], "page_id": "p2", "refs": [pages[1]["refs"][0]], "compose": {**pages[1]["compose"], "sections": [pages[1]["compose"]["sections"][0]]}},
                {
                    "page_id": "p3",
                    "title": "车票",
                    "layout": "solo",
                    "pack": "linen",
                    "refs": [pages[1]["refs"][1]],
                    "compose": {
                        "version": 3,
                        "pageTitle": "车票",
                        "pack": "linen",
                        "sections": [pages[1]["compose"]["sections"][1]],
                    },
                },
            ],
        }
        patched = client.patch(
            f"/api/v1/journals/{journal_id}",
            headers={**_headers(csrf), "If-Match": '"1"'},
            json={"book": moved, "compose": moved["pages"][0]["compose"]},
        )
        assert patched.status_code == 200, patched.text
        conflict = _turn(client, csrf, "把第二页写短一点，旧车票要留着。", trip_id)
        text = str(conflict.get("text") or "")
        assert "第 3 页" in text or "第3页" in text
        assert "第 2 页" in text or "第2页" in text
        current = client.get(f"/api/v1/journals/{journal_id}").json()
        assert current["revision"] == 2
        short = current["book"]["pages"][1]["compose"]["sections"][0]["content"]
        # 再对已经很短的第二页精简，不能给出可采用的空差异
        client.patch(
            f"/api/v1/journals/{journal_id}",
            headers={**_headers(csrf), "If-Match": f'"{current["revision"]}"'},
            json={
                "book": {
                    **current["book"],
                    "pages": [
                        current["book"]["pages"][0],
                        {
                            **current["book"]["pages"][1],
                            "compose": {
                                **current["book"]["pages"][1]["compose"],
                                "sections": [{**current["book"]["pages"][1]["compose"]["sections"][0], "content": short[:24]}],
                            },
                        },
                        current["book"]["pages"][2],
                    ],
                }
            },
        )
        empty = client.post(f"/api/v1/journals/{journal_id}/patch-preview", headers=_headers(csrf), json={"text": "把第二页写短一点"})
        assert empty.status_code == 200, empty.text
        preview = empty.json()
        if preview.get("before") == preview.get("after"):
            assert preview.get("adoptable") is False
            revision = client.get(f"/api/v1/journals/{journal_id}").json()["revision"]
            applied = client.post(
                f"/api/v1/journals/{journal_id}/patch-apply",
                headers={**_headers(csrf), "If-Match": f'"{revision}"'},
                json={"preview": preview},
            )
            assert applied.status_code == 200, applied.text
            assert applied.json()["revision"] == revision
        else:
            assert preview.get("adoptable") is True
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_keep_note_without_journal_auth_and_records_projection():
    app = _app()
    try:
        client, csrf = _login(app, f"r2r-{uuid.uuid4().hex[:8]}")
        trip_id = _seed_sh2(client, csrf)
        from app.services.quests import seed_completed

        listed = client.get("/api/v1/quests/active", params={"trip_id": trip_id})
        assert listed.status_code == 200
        # 工厂允许走业务接口：建议、接受、完成、留小记。
        suggested = client.post(
            "/api/v1/quests/suggest",
            headers=_headers(csrf),
            json={"mode": "game", "trigger": "user_request", "trip_id": trip_id, "context": {"minutes": 30}},
        )
        quest = (suggested.json() or {}).get("quest") or suggested.json()
        quest_id = quest.get("quest_id")
        assert quest_id, suggested.text
        if quest_id:
            client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "accept"})
            done = client.post(f"/api/v1/quests/{quest_id}/actions", headers=_headers(csrf), json={"action": "complete"})
            assert done.status_code == 200, done.text
            kept = client.post(
                f"/api/v1/quests/{quest_id}/materials",
                headers=_headers(csrf),
                json={"text": NOTE, "join_journal": False, "keep_note": True, "kind": "note"},
            )
            assert kept.status_code == 200, kept.text
            records = client.get(f"/api/v1/trips/{trip_id}/records").json()["items"]
            quest_row = next(item for item in records if item["kind"] == "quest" and item["id"] == quest_id)
            assert NOTE in (quest_row.get("text") or "")
            assert quest_row.get("in_journal") is False
            assert not quest_row.get("fragment")
            empty_join = client.post(
                f"/api/v1/quests/{quest_id}/materials",
                headers=_headers(csrf),
                json={"text": "", "join_journal": True, "kind": "note"},
            )
            assert empty_join.status_code in {200, 422}
            if empty_join.status_code == 200:
                again = client.get(f"/api/v1/trips/{trip_id}/records").json()["items"]
                row = next(item for item in again if item["id"] == quest_id)
                assert row.get("title") not in (row.get("text") or "") or NOTE in (row.get("text") or "")
                assert (row.get("text") or "") != row.get("title")
        badges = client.get("/api/v1/badges?mode=game").json()
        wall = str(badges)
        assert NOTE not in wall
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_mixed_turn_returns_two_independent_cards():
    app = _app()
    try:
        client, csrf = _login(app, f"r2d-{uuid.uuid4().hex[:8]}")
        trip_id = _seed_sh2(client, csrf)
        _seed_book(client, csrf, trip_id)
        body = _turn(client, csrf, M01, trip_id)
        assert body.get("action") in {"plan.patch.mixed", "mixed"}
        proposal = body.get("proposal") or {}
        journal = body.get("journal") or {}
        assert proposal.get("proposal_id")
        assert journal.get("before") and journal.get("after")
        assert proposal.get("task_id")
        assert journal.get("task_id")
        assert proposal.get("task_id") != journal.get("task_id")
        assert body.get("root_run_id")
        plan = client.get(f"/api/v1/trips/{trip_id}/plan").json()
        assert plan["revision"] == 1
        decided = _turn(client, csrf, M03, trip_id)
        text = str(decided.get("text") or "")
        assert "18:00" in text or "保留" in text
        after = client.get(f"/api/v1/trips/{trip_id}/plan").json()
        bund = next(item for item in after["plan"]["activities"] if item["id"] == "bund")
        assert bund["start"] == "18:00"
        book = client.get(f"/api/v1/trips/{trip_id}/journal").json()
        assert book["revision"] >= 2
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_two_day_materials_generate_two_pages():
    app = _app()
    try:
        client, csrf = _login(app, f"r2g2-{uuid.uuid4().hex[:8]}")
        trip_id = _seed_sh2(client, csrf)
        first = _turn(client, csrf, S08, trip_id)
        second = _turn(client, csrf, S09, trip_id)
        moments = client.get(f"/api/v1/trips/{trip_id}/journal/moments").json()["items"]
        days = {item.get("day") for item in moments}
        assert "2026-10-03" in days
        assert "2026-10-04" in days
        generated = _turn(client, csrf, S11, trip_id)
        book = (generated.get("journal") or {}).get("book") or {}
        assert book.get("page_count") == 2
        pages = book.get("pages") or []
        assert len(pages) == 2
        quotes = " ".join(item.get("quote") or "" for item in moments)
        assert "游船" not in quotes
        assert first.get("action") != "none"
        assert second.get("action") != "none"
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()


def test_local_plan_groups_by_spoken_day_when_user_asks_one_page_each():
    moments = [
        {"id": "m1", "quote": "昨天河边走了很久。", "day": "2026-10-03", "place": "苏州河", "status": "experienced"},
        {"id": "m2", "quote": "今天翻到旧车票。", "day": "2026-10-04", "place": "旧书店", "status": "experienced"},
    ]
    plan = local_plan(moments, "这两天")
    assert len(plan["pages"]) == 2


def test_companion_route_mixed_plan_and_patch():
    assert companion_route(M01) in {"mixed", "plan"}
    assert companion_route(S04) == "plan"
    assert companion_route(S06) == "plan"
