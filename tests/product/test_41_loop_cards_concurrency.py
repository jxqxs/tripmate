"""Place beside test_40_loop_p0_and_versions.py. Requires the TripMate fixture environment.
No model or real travel data. Events control ordering, with timeouts only to fail a stuck test.
"""
import asyncio
import importlib.util
import json
from pathlib import Path
import threading
import uuid
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from app.agents.loop import confirm
from app.api.plans import ProposalDraft, DecisionDraft
from app.services.pending_cards import read_pending
from app.services.trips import TripError, bind_user
from tools.m11_r7_qa import QaApp, headers, write_counts

spec = importlib.util.spec_from_file_location("r11_helpers", Path(__file__).with_name("test_40_loop_p0_and_versions.py"))
old = importlib.util.module_from_spec(spec)
spec.loader.exec_module(old)

@pytest.fixture
def qa(monkeypatch):
    monkeypatch.setenv("TM_AGENT_LOOP_LIVE","0")
    old._use_loop(monkeypatch)
    app=QaApp()
    try:
        yield app
    finally:
        app.close()

@pytest.mark.parametrize('cls',[ProposalDraft,DecisionDraft])
def test_request_models(cls):
    extra={} if cls is ProposalDraft else dict(decision="reject",preview_ref="test")
    for bad in (True, False, 1.0, "1", -1, None):
        with pytest.raises(ValidationError):
            cls.model_validate_json(json.dumps(dict(base_revision=bad,**extra)))
    for n in (0,1,2):
        assert cls.model_validate_json(json.dumps(dict(base_revision=n,**extra))).base_revision==n

def test_invalid_revision_has_no_api_side_effects(qa):
    _,_,owner,trip,seed,csrf,_,_=old._open(qa)
    runtime=qa.app.state.runtime
    _,third=old._three_turns(qa,csrf,str(trip))
    card=third["proposal"]
    before=write_counts(runtime,owner,trip)
    pending=read_pending(runtime,owner,trip)
    for v in (True,False,1.0,"1",-1,None):
        body={"base_revision":v,"goal":{"keep_locks":True,"reschedule":{"activity_id":seed["walk_id"],"start":"19:15"}}}
        r=qa.client.post(f"/api/v1/trips/{trip}/proposals",headers=headers(csrf),json=body)
        assert r.status_code==422
        d=qa.client.post(f"/api/v1/proposals/{card['proposal_id']}/decisions",
             headers={**headers(csrf),"If-Match":'"1"'},
             json=dict(base_revision=v,decision="reject",preview_ref=card["preview_ref"]))
        assert d.status_code==422
    assert before==write_counts(runtime,owner,trip)
    assert pending==read_pending(runtime,owner,trip)

@pytest.mark.parametrize('another_plan',[False,True],ids=['drop','replace'])
@pytest.mark.parametrize('fail_generation',[False,True],ids=['success','failed'])
def test_delayed_journal_save_keeps_latest_plan(qa,monkeypatch,another_plan,fail_generation):
    _,_,owner,trip,seed,csrf,_,_=old._open(qa)
    runtime=qa.app.state.runtime
    _,third=old._three_turns(qa,csrf,str(trip))
    plan=third["proposal"]
    book=third["journal_card"]
    book_id=book["card_id"]
    before=write_counts(runtime,owner,trip)
    actual_generate=confirm.generate_book
    attempts=[]
    async def run():
        started=asyncio.Event()
        release=asyncio.Event()
        async def gated(*a,**kw):
            attempts.append(1)
            started.set()
            await asyncio.wait_for(release.wait(),30)
            if fail_generation:
                raise TripError(503,'TEST_BOOK_UNAVAILABLE')
            return await actual_generate(*a,**kw)
        monkeypatch.setattr(confirm,'generate_book',gated)
        async def finish():
            try:
                res=await confirm.decide_journal_card(runtime,owner,trip,book_id,"accept","r111-book-"+uuid.uuid4().hex)
            except TripError as ex:
                if fail_generation and ex.code=="TEST_BOOK_UNAVAILABLE":
                    return "failed"
                raise
            return res["status"]
        task=asyncio.create_task(finish())
        try:
            await asyncio.wait_for(started.wait(),15)
            await asyncio.to_thread(old._reject_proposal,qa,csrf,plan)
            assert not read_pending(runtime,owner,trip).get("proposal")
            expected=None
            if another_plan:
                # A second independently created proposal is staged while the first book waits.
                # This tests storage merge separately from routing.
                from app.services.pending_cards import save_pending
                response=await asyncio.to_thread(qa.client.post,f"/api/v1/trips/{trip}/proposals",
                    headers=headers(csrf),json={"base_revision":1,"goal":{"keep_locks":True,
                    "reschedule":{"activity_id":seed["walk_id"],"start":"19:05"}}})
                assert response.status_code==200
                new=response.json()
                assert new["status"]=="needs_confirmation"
                expected=new["proposal_id"]
                assert expected!=plan["proposal_id"]
                current=read_pending(runtime,owner,trip)
                current["proposal"]={k:new[k] for k in ("proposal_id","base_revision","preview_ref")}
                current["proposal"]["summary"]="河岸散步改为 19:05"
                save_pending(runtime,owner,trip,current)
        finally:
            release.set()
            state=await asyncio.wait_for(task,30)
        assert state==("failed" if fail_generation else "accepted")
        assert len(attempts)==1
        assert (read_pending(runtime,owner,trip).get("proposal") or {}).get("proposal_id")==expected
        return expected
    expected=asyncio.run(run())
    pending=qa.client.get(f"/api/v1/trips/{trip}/pending-cards",headers=headers(csrf))
    assert pending.status_code==200
    assert (pending.json().get('proposal') or {}).get('proposal_id')==expected
    after=write_counts(runtime,owner,trip)
    assert after['plan_revision']==before['plan_revision']==1
    assert after['grants']==before['grants']+1
    assert after['books']==before['books']+int(not fail_generation)
    assert after['moments']==before['moments']+1

def test_both_proposal_scopes_are_checked(qa,monkeypatch):
    # Keep both versions of the storage check identical. Synthetic marker only.
    from app.agents.loop import bridge,limit,transport
    marker='fixture-'+uuid.uuid4().hex
    req='request-'+uuid.uuid4().hex
    _,_,owner,trip,_,_,_,_=old._open(qa)
    runtime=qa.app.state.runtime
    monkeypatch.setenv('TM_COMPANION_LOOP_SIM','0')
    monkeypatch.setenv('TM_AGENT_LOOP_LIVE','1')
    monkeypatch.setenv('DASHSCOPE_BASE_URL','http://offline.invalid')
    monkeypatch.setenv('DASHSCOPE_API_KEY',marker)
    monkeypatch.setenv('TM_COMPANION_LOOP_MODEL','qwen-plus')
    monkeypatch.setattr(limit,'begin_turn',lambda *a,**kw:1)
    monkeypatch.setattr(transport,'live_ledger_path',lambda:'fixture-only')
    monkeypatch.setattr(bridge,'_model',lambda *a,**kw:(old._ScriptModel("read"),"offline"))
    reply=asyncio.run(bridge.run_companion_loop(runtime,owner,trip,"r111-test","河岸散步改到 19:15 吧。",req))
    assert reply.get("proposal")
    with runtime.engine.begin() as c:
        bind_user(c,owner,runtime.environment)
        total,bad,good=c.execute(text("""
            SELECT count(*), count(*) FILTER (WHERE position(:marker in key)>0),
                   count(*) FILTER (WHERE key=:wanted AND scope=:trip_scope)
            FROM app.idempotency WHERE owner_id=:owner
            AND (scope=:legacy OR scope LIKE :family)
        """),dict(marker=marker, wanted=req+"-loop-plan",trip_scope=old.PROPOSE_SCOPE+":"+str(trip),
                  owner=owner,legacy=old.PROPOSE_SCOPE,family=old.PROPOSE_SCOPE+":%")).one()
    assert total>=1 and bad==0 and good==1


# ---------------------------------------------------------------------------
# R11.1：两个不同提案争用同一版本；独立连接与真实副作用
# ---------------------------------------------------------------------------
def test_two_different_proposals_race_same_version_http(qa, monkeypatch):
    from fastapi.testclient import TestClient
    from app.services.plans import DECIDE_SCOPE

    username, password, owner, trip, seed, csrf, _, _ = old._open(qa)
    runtime = qa.app.state.runtime
    p1 = qa.client.post(
        f"/api/v1/trips/{trip}/proposals",
        headers=headers(csrf, "r111-race-p1-create"),
        json={"base_revision": 1, "goal": {"keep_locks": True, "reschedule": {"activity_id": seed["walk_id"], "start": "19:15"}}},
    )
    p2 = qa.client.post(
        f"/api/v1/trips/{trip}/proposals",
        headers=headers(csrf, "r111-race-p2-create"),
        json={"base_revision": 1, "goal": {"keep_locks": True, "reschedule": {"activity_id": seed["walk_id"], "start": "19:25"}}},
    )
    assert p1.status_code == p2.status_code == 200, (p1.text, p2.text)
    proposal1, proposal2 = p1.json(), p2.json()
    assert proposal1["status"] == proposal2["status"] == "needs_confirmation"
    assert proposal1["proposal_id"] != proposal2["proposal_id"]
    state = old._install_bind_barrier(monkeypatch)
    outcomes = []
    errors = []
    lock = threading.Lock()

    def worker(proposal, key, request_alias):
        try:
            client = TestClient(qa.app, raise_server_exceptions=False)
            login = client.post("/api/v1/sessions", json={"username": username, "password": password})
            assert login.status_code == 200
            token = login.json()["csrf_token"]
            response = client.post(
                f"/api/v1/proposals/{proposal['proposal_id']}/decisions",
                headers={**headers(token, key), "If-Match": '"1"'},
                json={
                    "decision": "accept",
                    "base_revision": 1,
                    "preview_ref": proposal["preview_ref"],
                },
            )
            try:
                body = response.json()
            except Exception:
                body = {}
            with lock:
                outcomes.append(
                    {
                        "request": request_alias,
                        "http_status": response.status_code,
                        "status": body.get("status"),
                        "error_code": (body.get("error") or {}).get("code"),
                        "revision": body.get("revision"),
                    }
                )
        except Exception as exc:  # pragma: no cover - 替身异常也要记录
            with lock:
                errors.append({"request": request_alias, "exception": type(exc).__name__})

    threads = [
        threading.Thread(target=worker, args=(proposal1, "r111-race-1", "request-1"), name="r111-race-1"),
        threading.Thread(target=worker, args=(proposal2, "r111-race-2", "request-2"), name="r111-race-2"),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner, runtime.environment)
        revisions = conn.execute(
            text("SELECT count(*), coalesce(max(revision), 0) FROM app.plan_versions WHERE trip_id = :trip"),
            {"trip": trip},
        ).one()
        plan_payload = conn.execute(
            text("SELECT payload FROM app.plan_versions WHERE trip_id = :trip ORDER BY revision DESC LIMIT 1"),
            {"trip": trip},
        ).scalar_one()
        outbox = conn.execute(
            text("SELECT count(*) FROM app.outbox WHERE owner_id = :owner AND topic = 'plan.committed' AND payload->>'trip_id' = :trip"),
            {"owner": owner, "trip": str(trip)},
        ).scalar_one()
        statuses = {
            str(row[0]): row[1]
            for row in conn.execute(
                text("SELECT id, status FROM app.plan_proposals WHERE trip_id = :trip"),
                {"trip": trip},
            ).all()
        }
        decide_rows = conn.execute(
            text("SELECT count(*) FROM app.idempotency WHERE owner_id = :owner AND scope = :scope AND key IN (:k1, :k2)"),
            {"owner": owner, "scope": DECIDE_SCOPE, "k1": "r111-race-1", "k2": "r111-race-2"},
        ).scalar_one()
        connection_after = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
    if isinstance(plan_payload, str):
        plan_payload = json.loads(plan_payload)
    walk = next(item for item in plan_payload["activities"] if item["name"] == "河岸散步")
    evidence = {
        "test": "two_different_proposals_same_base_revision_http",
        "race": old._race_summary(state),
        "results": sorted(outcomes, key=lambda item: item["request"]),
        "unexpected_exceptions": sorted(errors, key=lambda item: item["request"]),
        "final_side_effects": {
            "plan_version_rows": int(revisions[0]),
            "max_revision": int(revisions[1]),
            "outbox_plan_committed": int(outbox),
            "decide_idempotency_rows": int(decide_rows),
            "accepted_proposals": sum(1 for value in statuses.values() if value == "accepted"),
            "needs_confirmation_proposals": sum(1 for value in statuses.values() if value == "needs_confirmation"),
            "walk_start": walk.get("start"),
            "walk_end": walk.get("end"),
        },
    }
    old._write_evidence("two-proposals-concurrency", evidence)
    assert not state["broken"] and state["arrived_count"] == 2 and len(state["released"]) == 2
    assert len(set(state["connection_aliases"].values())) == 2
    assert not errors, errors
    assert len(outcomes) == 2, outcomes
    assert [item["http_status"] for item in outcomes].count(200) == 1, outcomes
    winner = next(item for item in outcomes if item["http_status"] == 200)
    losers = [item for item in outcomes if item["http_status"] != 200]
    assert len(losers) == 1 and losers[0]["http_status"] in {409, 412}, outcomes
    loser = losers[0]
    assert winner["revision"] == 2 and winner["status"] == "ok"
    assert loser["error_code"] in {"VERSION_CONFLICT", "PROPOSAL_CLOSED", "PRECONDITION"}
    assert int(revisions[0]) == 2 and int(revisions[1]) == 2
    assert int(outbox) == 1
    assert int(decide_rows) == 1
    assert sum(1 for value in statuses.values() if value == "accepted") == 1
    assert sum(1 for value in statuses.values() if value == "needs_confirmation") == 1
    assert (walk.get("start"), walk.get("end")) in {("19:15", "19:45"), ("19:25", "19:55")}


# ---------------------------------------------------------------------------
# R11.1：待决存储写入只覆盖自己拥有的顶层字段，Redis/内存来源明确
# ---------------------------------------------------------------------------
def test_pending_storage_memory_merge_and_ask_preservation(monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace
    from redis.exceptions import RedisError
    from app.services.pending_cards import merge_pending, save_pending

    class OfflineRedis:
        def ping(self):
            raise RedisError("simulated offline")

    rt = SimpleNamespace(environment="fixture", redis=OfflineRedis(), pending_cards={})
    owner, trip = uuid.uuid4(), uuid.uuid4()
    base = {
        "proposal": {"proposal_id": "p1", "base_revision": 1, "preview_ref": "preview_1"},
        "journal_card": {"card_id": "j1", "status": "pending"},
        "ask": "time",
        "spoken": "old question",
    }
    assert merge_pending(rt, owner, trip, {}, base)
    # 只改 proposal，保留并发的 journal_card 与 ask/spoken
    before = deepcopy(base)
    after = deepcopy(base)
    after["proposal"] = {"proposal_id": "p2", "base_revision": 1, "preview_ref": "preview_2"}
    assert merge_pending(rt, owner, trip, before, after)
    current = read_pending(rt, owner, trip)
    assert current["proposal"]["proposal_id"] == "p2"
    assert current["journal_card"] == base["journal_card"]
    # 同一字段已被别的操作换掉，旧快照不能覆盖
    before = deepcopy(current)
    after = deepcopy(current)
    after["journal_card"] = {"card_id": "j1", "status": "accepted"}
    other = deepcopy(current)
    other["journal_card"] = {"card_id": "j2", "status": "pending"}
    save_pending(rt, owner, trip, other)
    assert merge_pending(rt, owner, trip, before, after) is False
    assert read_pending(rt, owner, trip)["journal_card"]["card_id"] == "j2"
    # 清除旧 ask/spoken 不应抹掉期间刚写入的新追问
    before = {"ask": "time", "spoken": "old"}
    save_pending(rt, owner, trip, {"ask": "activity", "spoken": "new"})
    assert merge_pending(rt, owner, trip, before, {}) is True
    preserved = read_pending(rt, owner, trip)
    assert preserved["ask"] == "activity" and preserved["spoken"] == "new"


def test_pending_redis_authoritative_multiprocess_and_recovery(qa):
    from copy import deepcopy
    from types import SimpleNamespace
    from redis.exceptions import RedisError
    from app.services import pending_cards as pending
    from app.services.cache import redis_ready
    from app.services.pending_cards import clear_pending, merge_pending, read_pending, save_pending

    runtime = qa.app.state.runtime
    assert runtime.environment == "fixture"
    assert redis_ready(runtime.redis), "local isolated Redis must be reachable for this test"
    owner, trip = uuid.uuid4(), uuid.uuid4()
    key = pending._key(runtime, owner, trip)
    runtime.redis.delete(key)
    try:
        # Redis 可用但键不存在时，进程内旧缓存不能让旧卡复活。
        if getattr(runtime, "pending_cards", None) is None:
            runtime.pending_cards = {}
        runtime.pending_cards[key] = json.dumps({"proposal": {"proposal_id": "stale-local"}})
        assert read_pending(runtime, owner, trip) == {}
        assert merge_pending(runtime, owner, trip, {}, {"ask": "time", "spoken": "from-redis"})
        raw = runtime.redis.get(key)
        assert raw and json.loads(raw)["ask"] == "time"
        # 第二个进程视角只共享 PostgreSQL/Redis 和空的进程内存，也能读同一份待决。
        other = SimpleNamespace(environment=runtime.environment, redis=runtime.redis, engine=runtime.engine, pending_cards={})
        assert read_pending(other, owner, trip)["spoken"] == "from-redis"
        # 另一个进程清掉 Redis 键后，本进程即使还留着旧内存，也不能恢复旧卡。
        clear_pending(other, owner, trip)
        runtime.pending_cards[key] = json.dumps({"proposal": {"proposal_id": "stale-local-2"}})
        assert runtime.redis.get(key) is None
        assert read_pending(runtime, owner, trip) == {}
        # Redis 短暂不可用时只写进程内存；恢复后读取仍以 Redis 为空为准，不复活过期本地卡。
        real_redis = runtime.redis
        class OfflineRedis:
            def ping(self):
                raise RedisError("simulated outage")
        runtime.redis = OfflineRedis()
        try:
            save_pending(runtime, owner, trip, {"ask": "page", "spoken": "offline"})
            assert json.loads(runtime.pending_cards[key])["ask"] == "page"
        finally:
            runtime.redis = real_redis
        assert real_redis.get(key) is None
        assert read_pending(runtime, owner, trip) == {}
    finally:
        runtime.redis.delete(key)
        if getattr(runtime, "pending_cards", None):
            runtime.pending_cards.pop(key, None)


def test_pending_redis_watch_conflict_retries_only_merge(qa, monkeypatch):
    from copy import deepcopy
    from app.services.pending_cards import merge_pending, read_pending, save_pending

    runtime = qa.app.state.runtime
    owner, trip = uuid.uuid4(), uuid.uuid4()
    base = {"proposal": {"proposal_id": "p1"}, "journal_card": {"card_id": "j1", "status": "pending"}}
    save_pending(runtime, owner, trip, base)
    real_redis = runtime.redis
    control = {"mode": "once", "conflicts": 0, "value": base.copy()}

    class ProxyPipeline:
        def __init__(self, pipe):
            self._pipe = pipe
        def __enter__(self):
            self._pipe.__enter__()
            return self
        def __exit__(self, *args):
            return self._pipe.__exit__(*args)
        def get(self, *args, **kwargs):
            value = self._pipe.get(*args, **kwargs)
            trigger = control["mode"] == "once" and control["conflicts"] == 0
            if control["mode"] == "always" or trigger:
                current = json.loads(value) if value else {}
                current["external_marker"] = f"write-{control['conflicts'] + 1}"
                control["conflicts"] += 1
                real_redis.set(control["key"], json.dumps(current, ensure_ascii=False))
            return value
        def __getattr__(self, name):
            return getattr(self._pipe, name)

    class WatchProxy:
        def ping(self):
            return real_redis.ping()
        def pipeline(self, *args, **kwargs):
            return ProxyPipeline(real_redis.pipeline(*args, **kwargs))
        def __getattr__(self, name):
            return getattr(real_redis, name)

    key = __import__("app.services.pending_cards", fromlist=["_key"])._key(runtime, owner, trip)
    control["key"] = key
    monkeypatch.setattr(runtime, "redis", WatchProxy())
    try:
        before = deepcopy(base)
        after = deepcopy(base)
        after["journal_card"] = {"card_id": "j1", "status": "accepted"}
        assert merge_pending(runtime, owner, trip, before, after) is True
        merged = read_pending(runtime, owner, trip)
        assert control["conflicts"] == 1
        assert merged["journal_card"]["status"] == "accepted"
        assert merged["external_marker"] == "write-1"

        # 连续 WATCH 冲突最多尝试五次；耗尽后返回 False，不产生半写。
        control.update({"mode": "always", "conflicts": 0})
        save_pending(runtime, owner, trip, base)
        before = deepcopy(base)
        after = deepcopy(base)
        after["journal_card"] = {"card_id": "j1", "status": "rejected"}
        assert merge_pending(runtime, owner, trip, before, after) is False
        assert control["conflicts"] == 5
        still = read_pending(runtime, owner, trip)
        assert still["journal_card"]["status"] == "pending"
    finally:
        runtime.redis.delete(key)


# ---------------------------------------------------------------------------
# R11.1：等待期间换卡 / 撤回来源 / 副作用后的保存冲突
# ---------------------------------------------------------------------------
def test_journal_card_replaced_while_generating_reads_back_book(qa, monkeypatch):
    from copy import deepcopy
    from app.services.pending_cards import save_pending

    _, _, owner, trip, seed, csrf, _, _ = old._open(qa)
    runtime = qa.app.state.runtime
    _, third = old._three_turns(qa, csrf, str(trip))
    plan = third["proposal"]
    old_card = third["journal_card"]
    old_card_id = old_card["card_id"]
    before = write_counts(runtime, owner, trip)
    actual_generate = confirm.generate_book
    attempts = []
    new_card_id = [None]

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def gated(*a, **kw):
            attempts.append(1)
            started.set()
            await asyncio.wait_for(release.wait(), 30)
            return await actual_generate(*a, **kw)

        monkeypatch.setattr(confirm, "generate_book", gated)
        task = asyncio.create_task(confirm.decide_journal_card(runtime, owner, trip, old_card_id, "accept", "r111-replace-" + uuid.uuid4().hex))
        try:
            await asyncio.wait_for(started.wait(), 15)
            current = read_pending(runtime, owner, trip)
            replacement = deepcopy(current)
            new_card_id[0] = str(uuid.uuid4())
            replacement["journal_card"] = {
                "card_id": new_card_id[0],
                "summary": "新的手账卡",
                "sources": deepcopy((current.get("journal_card") or {}).get("sources") or []),
                "status": "pending",
                "revision": (current.get("journal_card") or {}).get("revision"),
            }
            save_pending(runtime, owner, trip, replacement)
        finally:
            release.set()
            result = await asyncio.wait_for(task, 30)
        return result

    result = asyncio.run(run())
    assert result["status"] == "accepted" and result.get("journal_id")
    assert len(attempts) == 1
    pending = read_pending(runtime, owner, trip)
    assert pending["journal_card"]["card_id"] == new_card_id[0]
    assert pending["journal_card"]["status"] == "pending"
    assert pending["proposal"]["proposal_id"] == plan["proposal_id"]
    cards = qa.client.get(f"/api/v1/trips/{trip}/pending-cards", headers=headers(csrf)).json()
    assert cards["journal_card"]["card_id"] == new_card_id[0]
    assert cards["proposal"]["proposal_id"] == plan["proposal_id"]
    after = write_counts(runtime, owner, trip)
    assert after["grants"] == before["grants"] + 1
    assert after["books"] == before["books"] + 1
    assert after["moments"] == before["moments"] + 1
    assert after["plan_revision"] == 1
    retry = qa.client.post(
        f"/api/v1/trips/{trip}/loop-journal/{old_card_id}/decisions",
        headers=headers(csrf, "r111-replace-old-retry"),
        json={"decision": "accept"},
    )
    assert retry.status_code == 404
    assert write_counts(runtime, owner, trip) == after


def test_journal_card_replaced_while_generation_fails_keeps_authorization(qa, monkeypatch):
    from copy import deepcopy
    from app.services.pending_cards import save_pending

    _, _, owner, trip, seed, csrf, _, _ = old._open(qa)
    runtime = qa.app.state.runtime
    _, third = old._three_turns(qa, csrf, str(trip))
    old_card_id = third["journal_card"]["card_id"]
    before = write_counts(runtime, owner, trip)
    attempts = []
    new_card_id = [None]

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def gated(*a, **kw):
            attempts.append(1)
            started.set()
            await asyncio.wait_for(release.wait(), 30)
            raise TripError(503, "TEST_BOOK_UNAVAILABLE")

        monkeypatch.setattr(confirm, "generate_book", gated)
        task = asyncio.create_task(confirm.decide_journal_card(runtime, owner, trip, old_card_id, "accept", "r111-replace-fail-" + uuid.uuid4().hex))
        try:
            await asyncio.wait_for(started.wait(), 15)
            current = read_pending(runtime, owner, trip)
            replacement = deepcopy(current)
            new_card_id[0] = str(uuid.uuid4())
            replacement["journal_card"] = {
                "card_id": new_card_id[0],
                "summary": "新的手账卡",
                "sources": deepcopy((current.get("journal_card") or {}).get("sources") or []),
                "status": "pending",
                "revision": (current.get("journal_card") or {}).get("revision"),
            }
            save_pending(runtime, owner, trip, replacement)
        finally:
            release.set()
            try:
                await asyncio.wait_for(task, 30)
                error_code = None
            except TripError as exc:
                error_code = exc.code
        return error_code

    code = asyncio.run(run())
    assert code == "PENDING_CHANGED"
    assert len(attempts) == 1
    pending = read_pending(runtime, owner, trip)
    assert pending["journal_card"]["card_id"] == new_card_id[0]
    assert pending["journal_card"]["status"] == "pending"
    assert "book_failed" not in pending["journal_card"]
    after = write_counts(runtime, owner, trip)
    assert after["grants"] == before["grants"] + 1
    assert after["books"] == before["books"]
    assert after["moments"] == before["moments"] + 1
    cards = qa.client.get(f"/api/v1/trips/{trip}/pending-cards", headers=headers(csrf)).json()
    assert cards["journal_card"]["card_id"] == new_card_id[0]
    # 不自动再次授权或成书。
    assert len(attempts) == 1
    assert write_counts(runtime, owner, trip) == after


def test_source_revoked_while_generating_drops_stale_card(qa, monkeypatch):
    _, _, owner, trip, seed, csrf, _, _ = old._open(qa)
    runtime = qa.app.state.runtime
    _, third = old._three_turns(qa, csrf, str(trip))
    plan = third["proposal"]
    old_card_id = third["journal_card"]["card_id"]
    before = write_counts(runtime, owner, trip)
    actual_generate = confirm.generate_book
    attempts = []

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def gated(*a, **kw):
            attempts.append(1)
            started.set()
            await asyncio.wait_for(release.wait(), 30)
            return await actual_generate(*a, **kw)

        monkeypatch.setattr(confirm, "generate_book", gated)
        task = asyncio.create_task(confirm.decide_journal_card(runtime, owner, trip, old_card_id, "accept", "r111-revoke-" + uuid.uuid4().hex))
        try:
            await asyncio.wait_for(started.wait(), 15)
            revoked = await asyncio.to_thread(
                qa.client.post,
                f"/api/v1/quests/{seed['quest_id']}/actions",
                headers=headers(csrf, "r111-revoke-during-wait"),
                json={"action": "forget"},
            )
            assert revoked.status_code == 200, revoked.text
        finally:
            release.set()
            try:
                await asyncio.wait_for(task, 30)
                code = None
            except TripError as exc:
                code = exc.code
        return code

    code = asyncio.run(run())
    assert code == "SOURCE_CHANGED"
    assert len(attempts) == 1
    pending = read_pending(runtime, owner, trip)
    assert "journal_card" not in pending
    assert pending["proposal"]["proposal_id"] == plan["proposal_id"]
    cards = qa.client.get(f"/api/v1/trips/{trip}/pending-cards", headers=headers(csrf)).json()
    assert "journal_card" not in cards
    retry = qa.client.post(
        f"/api/v1/trips/{trip}/loop-journal/{old_card_id}/decisions",
        headers=headers(csrf, "r111-revoke-retry"),
        json={"decision": "accept"},
    )
    assert retry.status_code == 404
    after = write_counts(runtime, owner, trip)
    assert after["grants"] == before["grants"]
    assert after["moments"] == before["moments"] + 1
    assert len(attempts) == 1


def test_journal_save_watch_conflict_after_generation_does_not_repeat_effects(qa, monkeypatch):
    from copy import deepcopy

    _, _, owner, trip, seed, csrf, _, _ = old._open(qa)
    runtime = qa.app.state.runtime
    _, third = old._three_turns(qa, csrf, str(trip))
    old._reject_proposal(qa, csrf, third["proposal"])
    card_id = third["journal_card"]["card_id"]
    before = write_counts(runtime, owner, trip)
    actual_generate = confirm.generate_book
    real_redis = runtime.redis
    control = {"armed": False, "conflicts": 0}
    attempts = []

    class ProxyPipeline:
        def __init__(self, pipe):
            self._pipe = pipe
        def __enter__(self):
            self._pipe.__enter__()
            return self
        def __exit__(self, *args):
            return self._pipe.__exit__(*args)
        def get(self, *args, **kwargs):
            value = self._pipe.get(*args, **kwargs)
            if control["armed"]:
                control["armed"] = False
                control["conflicts"] += 1
                current = json.loads(value) if value else {}
                current["external_field"] = "kept"
                real_redis.set(control["key"], json.dumps(current, ensure_ascii=False))
            return value
        def __getattr__(self, name):
            return getattr(self._pipe, name)

    class WatchProxy:
        def ping(self):
            return real_redis.ping()
        def pipeline(self, *args, **kwargs):
            return ProxyPipeline(real_redis.pipeline(*args, **kwargs))
        def __getattr__(self, name):
            return getattr(real_redis, name)

    from app.services import pending_cards as pending

    control["key"] = pending._key(runtime, owner, trip)

    async def run():
        async def spy(*a, **kw):
            attempts.append(1)
            result = await actual_generate(*a, **kw)
            control["armed"] = True  # 成书副作用发生后才触发一次真实 WATCH 冲突
            return result

        monkeypatch.setattr(confirm, "generate_book", spy)
        monkeypatch.setattr(runtime, "redis", WatchProxy())
        try:
            return await confirm.decide_journal_card(runtime, owner, trip, card_id, "accept", "r111-watch-" + uuid.uuid4().hex)
        finally:
            runtime.redis = real_redis

    result = asyncio.run(run())
    try:
        assert result["status"] == "accepted"
        assert len(attempts) == 1
        assert control["conflicts"] == 1
        after = write_counts(runtime, owner, trip)
        assert after["grants"] == before["grants"] + 1
        assert after["books"] == before["books"] + 1
        assert after["moments"] == before["moments"] + 1
        pending_state = read_pending(runtime, owner, trip)
        assert pending_state["journal_card"]["status"] == "accepted"
        assert pending_state["external_field"] == "kept"
    finally:
        real_redis.delete(control["key"])
