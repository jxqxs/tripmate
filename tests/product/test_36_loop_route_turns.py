"""R9 Part B：个性化记忆与路线筛选的五轮对话与五类反例。"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from app.memory.preferences import list_preferences, retrieve_preferences, save_preference
from app.services.pending_cards import read_pending
from app.services.route_recommend import plan_route, seed_route_fixture
from app.services.trips import bind_user
from tools.m11_r7_qa import CLOCK, QaApp, headers, plan_body, write_counts

ZONE = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 10, 4, 19, 0, tzinfo=ZONE)
CONTEXT = {
    "origin_ref": "river",
    "origin_label": "河岸",
    "destination_ref": "station",
    "destination_label": "车站",
    "provider": "fixture",
}
CANDIDATES = [
    {"ref": "brick", "label": "车站旧楼", "tags": ["红砖老建筑"], "stay_min": 30},
    {"ref": "terrace", "label": "江畔看台", "tags": ["江景"], "stay_min": 30},
    {"ref": "tower", "label": "钟楼", "tags": ["地标"], "stay_min": 30},
]
LEGS = [
    {"origin_ref": "river", "destination_ref": "brick", "seconds": 420, "distance_m": 520},
    {"origin_ref": "brick", "destination_ref": "station", "seconds": 480, "distance_m": 610},
    {"origin_ref": "river", "destination_ref": "terrace", "seconds": 240, "distance_m": 300},
    {"origin_ref": "terrace", "destination_ref": "station", "seconds": 300, "distance_m": 380},
    {"origin_ref": "river", "destination_ref": "tower", "seconds": 600, "distance_m": 760},
    {"origin_ref": "tower", "destination_ref": "station", "seconds": 780, "distance_m": 960},
]


def _use_loop(monkeypatch):
    monkeypatch.setenv("TM_COMPANION_LOOP", "1")
    monkeypatch.setenv("TM_COMPANION_LOOP_SIM", "1")


def _new_trip(qa: QaApp, csrf: str, title: str = "虚构河岸") -> str:
    created = qa.client.post("/api/v1/trips", headers=headers(csrf), json={"title": title})
    assert created.status_code == 200, created.text
    trip_id = created.json()["trip_id"]
    started = qa.client.post(
        f"/api/v1/trips/{trip_id}/plan",
        headers=headers(csrf),
        json={"plan": plan_body(travel=20, walk_id="w" + uuid.uuid4().hex[:8], return_id="r" + uuid.uuid4().hex[:8], swap=False)},
    )
    assert started.status_code == 200, started.text
    return trip_id


def _fixture(runtime, owner: uuid.UUID, trip_id: str, *, candidates=None, legs=None, observed_at=NOW):
    seed_route_fixture(
        runtime,
        owner,
        uuid.UUID(trip_id),
        context=CONTEXT,
        candidates=CANDIDATES if candidates is None else candidates,
        legs=(
            [
                {**leg, "observed_at": observed_at.isoformat(), "provider": "fixture"}
                for leg in (LEGS if legs is None else legs)
            ]
        ),
    )


def _turn(qa: QaApp, csrf: str, trip_id: str, text: str, thread_id: str | None = None) -> dict:
    body = {"text": text, "persona": "gentle", "trip_id": trip_id}
    if thread_id:
        body["thread_id"] = thread_id
    response = qa.client.post("/api/v1/turns", headers=headers(csrf), json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["branch"] == "loop"
    assert payload["model_source"] == "simulated"
    return payload


def _assert_read_only(before: dict, after: dict):
    assert after["plan_revision"] == before["plan_revision"]
    assert after["proposals"] == before["proposals"]
    assert after["books"] == before["books"]
    assert after["grants"] == before["grants"]
    assert after["moments"] == before["moments"]


def test_part_b_five_turns_retrieval_revocation_and_new_thread(monkeypatch):
    _use_loop(monkeypatch)
    qa = QaApp()
    try:
        CLOCK["now"] = NOW
        username, password, owner = qa.provision("r9")
        csrf = qa.login(username, password)
        trip_id = _new_trip(qa, csrf)
        runtime = qa.app.state.runtime
        _fixture(runtime, owner, trip_id)
        before = write_counts(runtime, owner, uuid.UUID(trip_id))

        first = _turn(qa, csrf, trip_id, "这趟我喜欢拍红砖老建筑，两段路加起来最多走 20 分钟。帮我记住。")
        assert "红砖老建筑" in first["text"] and "20 分钟" in first["text"]
        saved = list_preferences(runtime, owner, uuid.UUID(trip_id))
        values = {item["key"]: item["value"] for item in saved["items"]}
        assert values == {"interest": "红砖老建筑", "walk_max_min": "20"}
        assert all(str(item["scope"]).startswith("trip") for item in saved["items"])

        second = _turn(qa, csrf, trip_id, "现在 19 点，我在河岸。返程之前还够去哪儿逛一会？先别动行程。", first["thread_id"])
        text2 = second["text"]
        for needle in ("我会选车站旧楼", "7 分钟", "8 分钟", "19:45", "两段共走 15 分钟", "15 分钟缓冲", "还余 30 分钟"):
            assert needle in text2
        assert "红砖老建筑" in text2
        assert "地图未提供营业信息" in text2
        assert second["action"] == "chat" and second["card"] is None
        assert runtime.upstream_calls.get("walking", 0) >= 6
        _assert_read_only(before, write_counts(runtime, owner, uuid.UUID(trip_id)))

        third = _turn(qa, csrf, trip_id, "今天累了，这一次最多只想走 10 分钟。", first["thread_id"])
        text3 = third["text"]
        assert "我会选江畔看台" in text3 and "两段共走 9 分钟" in text3 and "19:39" in text3 and "还余 36 分钟" in text3
        assert "给定路线中没有同时满足 10 分钟和红砖老建筑偏好的地点" in text3
        # 单次覆盖不修改已保存偏好
        saved_after_override = list_preferences(runtime, owner, uuid.UUID(trip_id))
        assert {item["key"]: item["value"] for item in saved_after_override["items"]} == {"interest": "红砖老建筑", "walk_max_min": "20"}
        _assert_read_only(before, write_counts(runtime, owner, uuid.UUID(trip_id)))

        fourth = _turn(qa, csrf, trip_id, "把我喜欢拍红砖建筑这条偏好忘掉，保留走路的要求。", first["thread_id"])
        assert "已忘掉兴趣偏好" in fourth["text"]
        assert "20 分钟" in fourth["text"]
        saved_after_revoke = list_preferences(runtime, owner, uuid.UUID(trip_id))
        assert {item["key"]: item["value"] for item in saved_after_revoke["items"]} == {"walk_max_min": "20"}
        retrieval = retrieve_preferences(runtime, owner, uuid.UUID(trip_id))
        assert not [item for item in retrieval["items"] if item["key"] == "interest"]
        assert retrieval["retrieval"]["mode"] == "keyword_only"
        assert retrieval["retrieval"]["vector_status"] == "skipped_no_outbound_authorization"
        assert "红砖" not in json.dumps(retrieval, ensure_ascii=False)

        fifth = _turn(qa, csrf, trip_id, "重新帮我选一个，把参考依据也告诉我。", first["thread_id"])
        text5 = fifth["text"]
        for needle in ("我会选江畔看台", "两段共走 9 分钟", "19:39", "还余 36 分钟"):
            assert needle in text5
        assert "红砖" not in text5
        _assert_read_only(before, write_counts(runtime, owner, uuid.UUID(trip_id)))

        # 同一趟旅行只有一条对话，不带线程编号也续回这条线程，并使用撤回后的有效偏好
        fresh = _turn(qa, csrf, trip_id, "现在 19 点，我在河岸。返程之前还够去哪儿逛一会？先别动行程。", None)
        assert fresh["thread_id"] == fifth["thread_id"]
        assert "红砖" not in fresh["text"]
        assert "江畔看台" in fresh["text"]
        _assert_read_only(before, write_counts(runtime, owner, uuid.UUID(trip_id)))
        assert read_pending(runtime, str(owner), trip_id) == {}
        assert qa.app.state.runtime.clock().isoformat() == NOW.isoformat()
    finally:
        qa.close()
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)


def test_part_b_cross_account_and_cross_trip_isolation(monkeypatch):
    _use_loop(monkeypatch)
    qa = QaApp()
    try:
        CLOCK["now"] = NOW
        runtime = qa.app.state.runtime
        user_a, pass_a, owner_a = qa.provision("r9a")
        csrf_a = qa.login(user_a, pass_a)
        trip_a = _new_trip(qa, csrf_a, "甲旅行")
        trip_a2 = _new_trip(qa, csrf_a, "甲第二趟")
        private_label = "甲的秘密红砖仓库"
        _fixture(
            runtime,
            owner_a,
            trip_a,
            candidates=[
                {"ref": "secret", "label": private_label, "tags": ["红砖老建筑"], "stay_min": 20},
                *CANDIDATES,
            ],
            legs=[{"origin_ref": "river", "destination_ref": "secret", "seconds": 120, "distance_m": 150}, {"origin_ref": "secret", "destination_ref": "station", "seconds": 120, "distance_m": 150}, *LEGS],
        )
        save_preference(runtime, owner_a, uuid.UUID(trip_a), "interest", "红砖老建筑")
        save_preference(runtime, owner_a, uuid.UUID(trip_a), "walk_max_min", 20)
        _fixture(runtime, owner_a, trip_a2)
        before_a2 = write_counts(runtime, owner_a, uuid.UUID(trip_a2))

        # 同一账号换一趟旅行：不能读到甲的候选和偏好
        answer_a2 = _turn(qa, csrf_a, trip_a2, "现在 19 点，我在河岸。返程之前还够去哪儿逛一会？先别动行程。")
        assert "我会选江畔看台" in answer_a2["text"]
        assert private_label not in json.dumps(answer_a2, ensure_ascii=False)
        assert "红砖老建筑" not in json.dumps(answer_a2, ensure_ascii=False)
        assert list_preferences(runtime, owner_a, uuid.UUID(trip_a2))["items"] == []
        _assert_read_only(before_a2, write_counts(runtime, owner_a, uuid.UUID(trip_a2)))

        user_b, pass_b, owner_b = qa.provision("r9b")
        csrf_b = qa.login(user_b, pass_b)
        trip_b = _new_trip(qa, csrf_b, "乙旅行")
        _fixture(runtime, owner_b, trip_b)
        before_b = write_counts(runtime, owner_b, uuid.UUID(trip_b))

        # 换账号：同问句不能带入甲的候选/偏好；访问甲的旅行也不能越权
        answer_b = _turn(qa, csrf_b, trip_b, "现在 19 点，我在河岸。返程之前还够去哪儿逛一会？先别动行程。")
        assert "我会选江畔看台" in answer_b["text"]
        assert private_label not in json.dumps(answer_b, ensure_ascii=False)
        assert "红砖老建筑" not in json.dumps(answer_b, ensure_ascii=False)
        assert list_preferences(runtime, owner_b, uuid.UUID(trip_b))["items"] == []
        denied = qa.client.post(
            "/api/v1/turns",
            headers=headers(csrf_b),
            json={"text": "现在 19 点，我在河岸。返程之前还够去哪儿逛一会？", "persona": "gentle", "trip_id": trip_a},
        )
        assert denied.status_code == 404
        assert private_label not in denied.text and "红砖老建筑" not in denied.text
        _assert_read_only(before_b, write_counts(runtime, owner_b, uuid.UUID(trip_b)))
    finally:
        qa.close()
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)


def test_part_b_preference_correction_and_conflicting_sources(monkeypatch):
    _use_loop(monkeypatch)
    qa = QaApp()
    try:
        CLOCK["now"] = NOW
        runtime = qa.app.state.runtime
        username, password, owner = qa.provision("r9c")
        csrf = qa.login(username, password)
        trip_id = _new_trip(qa, csrf)
        _fixture(runtime, owner, trip_id)
        before = write_counts(runtime, owner, uuid.UUID(trip_id))

        _turn(qa, csrf, trip_id, "这趟我喜欢拍红砖老建筑，两段路加起来最多走 20 分钟。帮我记住。")
        first = _turn(qa, csrf, trip_id, "现在 19 点，我在河岸。返程之前还够去哪儿逛一会？先别动行程。")
        assert "我会选车站旧楼" in first["text"]

        # 显式更正走路上限 20 -> 10，新版本生效，旧版本不可再被召回
        corrected = _turn(qa, csrf, trip_id, "这趟步行最多改成 10 分钟，帮我记住。", first["thread_id"])
        assert "10 分钟" in corrected["text"]
        listed = list_preferences(runtime, owner, uuid.UUID(trip_id))
        walk = next(item for item in listed["items"] if item["key"] == "walk_max_min")
        assert walk["value"] == "10" and walk["version"] >= 2
        assert len([item for item in listed["items"] if item["key"] == "walk_max_min"]) == 1
        bundle = retrieve_preferences(runtime, owner, uuid.UUID(trip_id))
        assert len([item for item in bundle["items"] if item["key"] == "walk_max_min"]) == 1
        assert any(item["version"] == walk["version"] for item in bundle["items"] if item["key"] == "walk_max_min")
        refs = bundle["retrieval"]["refs"]
        assert refs and all(ref in {item["ref"] for item in bundle["items"]} for ref in refs)

        rec = plan_route(runtime, owner, uuid.UUID(trip_id), start=NOW, locked_at=datetime(2026, 10, 4, 20, 30, tzinfo=ZONE), buffer_min=15, as_of=NOW)
        assert rec["status"] == "ok"
        assert rec["choices"][0]["label"] == "江畔看台"
        assert rec["choices"][0]["walk_min"] == 9
        assert [item["label"] for item in rec["choices"]] == ["江畔看台"]
        assert any(item["label"] == "车站旧楼" and item["reason"] == "over_walk_limit" for item in rec["skipped"])
        second = _turn(qa, csrf, trip_id, "现在 19 点，我在河岸。返程之前还够去哪儿逛一会？先别动行程。", first["thread_id"])
        assert "我会选江畔看台" in second["text"] and "两段共走 9 分钟" in second["text"]
        _assert_read_only(before, write_counts(runtime, owner, uuid.UUID(trip_id)))

        # 同键不同值两份活跃来源注入：应追问冲突，不给确定推荐、不改行程
        conflict_bundle = {
            "items": [
                {"ref": "pref-a", "key": "walk_max_min", "value": 10, "version": 1, "scope": f"trip:{trip_id}", "purpose": "route_recommendation", "allow_model": True, "source_ref": "src-a", "text": "最多走 10 分钟"},
                {"ref": "pref-b", "key": "walk_max_min", "value": 20, "version": 1, "scope": f"trip:{trip_id}", "purpose": "route_recommendation", "allow_model": True, "source_ref": "src-b", "text": "最多走 20 分钟"},
            ],
            "current_versions": {"pref-a": 1, "pref-b": 1},
            "retrieval": {"mode": "keyword_only", "vector_results": [], "lexical_results": [], "refs": [], "versions": {}},
        }
        monkeypatch.setattr("app.services.route_recommend.retrieve_preferences", lambda *a, **k: conflict_bundle)
        conflicted = plan_route(runtime, owner, uuid.UUID(trip_id), start=NOW, locked_at=datetime(2026, 10, 4, 20, 30, tzinfo=ZONE), buffer_min=15, as_of=NOW)
        assert conflicted["status"] == "ask"
        assert conflicted["slot"] == "walk_max_min"
        assert conflicted["choices"] == []
        assert conflicted["plan_changed"] is False and conflicted["read_only"] is True
        _assert_read_only(before, write_counts(runtime, owner, uuid.UUID(trip_id)))
    finally:
        qa.close()
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)


def test_part_b_route_failures_are_explicit_and_never_zero_filled(monkeypatch):
    _use_loop(monkeypatch)
    qa = QaApp()
    try:
        CLOCK["now"] = NOW
        runtime = qa.app.state.runtime
        username, password, owner = qa.provision("r9d")
        csrf = qa.login(username, password)

        def check_need_route(trip_id: str, result: dict):
            assert result["status"] == "need_route", result
            assert result["choices"] == []
            assert result["read_only"] is True and result["plan_changed"] is False
            assert "无法核实" in result["message"]
            assert "肯定赶得上" not in result["message"]

        # 缺第二段
        missing = _new_trip(qa, csrf, "缺返程段")
        _fixture(runtime, owner, missing, candidates=[CANDIDATES[1]], legs=[LEGS[2]])
        check_need_route(
            missing,
            plan_route(runtime, owner, uuid.UUID(missing), start=NOW, locked_at=datetime(2026, 10, 4, 20, 30, tzinfo=ZONE), buffer_min=15, as_of=NOW),
        )

        # 路况过期（11 分钟前，TTL 10 分钟）
        expired = _new_trip(qa, csrf, "路线过期")
        _fixture(runtime, owner, expired, observed_at=NOW - timedelta(minutes=11))
        check_need_route(
            expired,
            plan_route(runtime, owner, uuid.UUID(expired), start=NOW, locked_at=datetime(2026, 10, 4, 20, 30, tzinfo=ZONE), buffer_min=15, as_of=NOW),
        )

        # 空数据（没有任何路段）
        empty = _new_trip(qa, csrf, "空路线")
        _fixture(runtime, owner, empty, legs=[])
        check_need_route(
            empty,
            plan_route(runtime, owner, uuid.UUID(empty), start=NOW, locked_at=datetime(2026, 10, 4, 20, 30, tzinfo=ZONE), buffer_min=15, as_of=NOW),
        )

        # 零秒/缺时长不能按 0 分钟补算
        zero = _new_trip(qa, csrf, "零时长")
        _fixture(
            runtime,
            owner,
            zero,
            candidates=[CANDIDATES[1]],
            legs=[{**LEGS[2], "seconds": 0}, {**LEGS[3], "seconds": None, "status": "partial"}],
        )
        check_need_route(
            zero,
            plan_route(runtime, owner, uuid.UUID(zero), start=NOW, locked_at=datetime(2026, 10, 4, 20, 30, tzinfo=ZONE), buffer_min=15, as_of=NOW),
        )

        # 起点错位：上游返回的查询范围和落库记录 origin 与当前查询不一致
        mismatch = _new_trip(qa, csrf, "起点错位")
        _fixture(runtime, owner, mismatch)

        def wrong_origin(*args, **kwargs):
            out = {
                "query_scope": {"provider": "fixture", "origin_ref": "other_place", "destination_ref": "station", "mode": "walking", "as_of": NOW.isoformat()},
                "items": [],
                "status": "ok",
            }
            for leg in LEGS:
                if leg["destination_ref"] in {"river", "other_place"}:
                    continue
                out["items"].append(
                    {
                        "origin_ref": "other_place",
                        "destination_ref": leg["destination_ref"],
                        "seconds": leg["seconds"],
                        "distance_m": leg["distance_m"],
                        "status": "ok",
                        "observed_at": NOW.isoformat(),
                        "provider": "fixture",
                    }
                )
            return out

        import app.services.route_recommend as route_module

        original_lookup = route_module.lookup
        monkeypatch.setattr(route_module, "lookup", wrong_origin)
        check_need_route(
            mismatch,
            plan_route(runtime, owner, uuid.UUID(mismatch), start=NOW, locked_at=datetime(2026, 10, 4, 20, 30, tzinfo=ZONE), buffer_min=15, as_of=NOW),
        )
        monkeypatch.setattr(route_module, "lookup", original_lookup)

        # 业务失败：walking 工具异常，仍只读回退
        failing = _new_trip(qa, csrf, "工具失败")
        _fixture(runtime, owner, failing)
        before = write_counts(runtime, owner, uuid.UUID(failing))

        def upstream_boom(*args, **kwargs):
            raise RuntimeError("walking provider down")

        monkeypatch.setattr("app.services.route_recommend.lookup", upstream_boom)
        failed = plan_route(runtime, owner, uuid.UUID(failing), start=NOW, locked_at=datetime(2026, 10, 4, 20, 30, tzinfo=ZONE), buffer_min=15, as_of=NOW)
        check_need_route(failing, failed)
        _assert_read_only(before, write_counts(runtime, owner, uuid.UUID(failing)))

        # 通过 /turns 询问同样不展示肯定、不改行程
        turned = _turn(qa, csrf, failing, "现在 19 点，我在河岸。返程之前还够去哪儿逛一会？先别动行程。")
        assert "无法核实" in turned["text"] and "肯定赶得上" not in turned["text"]
        assert "车站旧楼" not in turned["text"] and "江畔看台" not in turned["text"]
        _assert_read_only(before, write_counts(runtime, owner, uuid.UUID(failing)))
        assert read_pending(runtime, str(owner), failing) == {}
    finally:
        qa.close()
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)


def test_part_b_time_boundary_exact_zero_slack_and_one_second_late(monkeypatch):
    _use_loop(monkeypatch)
    qa = QaApp()
    try:
        CLOCK["now"] = NOW
        runtime = qa.app.state.runtime
        username, password, owner = qa.provision("r9e")
        csrf = qa.login(username, password)
        trip_id = _new_trip(qa, csrf)
        locked = datetime(2026, 10, 4, 20, 30, tzinfo=ZONE)
        candidates = [
            {"ref": "brick", "label": "车站旧楼", "tags": ["红砖老建筑"], "stay_min": 60},
            CANDIDATES[1],
        ]
        _fixture(runtime, owner, trip_id, candidates=candidates)
        exact = plan_route(runtime, owner, uuid.UUID(trip_id), start=NOW, locked_at=locked, buffer_min=15, as_of=NOW)
        assert exact["status"] == "ok"
        chosen = next(item for item in exact["choices"] if item["label"] == "车站旧楼")
        assert chosen["basis"]["slack_seconds"] == 0
        assert chosen["walk_min"] == 15
        assert chosen["arrival"] == "2026-10-04T20:15:00+08:00"
        assert chosen["basis"]["locked_at"] == "2026-10-04T20:30:00+08:00"

        # 第二段多 1 秒即构成返程冲突，不能四舍五入或沿用旧推荐
        late_legs = [dict(leg) for leg in LEGS]
        next(leg for leg in late_legs if leg["origin_ref"] == "brick" and leg["destination_ref"] == "station")["seconds"] = 481
        _fixture(runtime, owner, trip_id, candidates=candidates, legs=late_legs)
        late = plan_route(runtime, owner, uuid.UUID(trip_id), start=NOW, locked_at=locked, buffer_min=15, as_of=NOW)
        assert late["status"] == "ok"
        assert "车站旧楼" not in [item["label"] for item in late["choices"]]
        rejected = next(item for item in late["skipped"] if item["label"] == "车站旧楼")
        assert rejected["reason"] == "return_conflict"
        assert late["choices"][0]["label"] == "江畔看台"
    finally:
        qa.close()
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)


def test_part_b_lock_change_recomputes_and_never_writes(monkeypatch):
    _use_loop(monkeypatch)
    qa = QaApp()
    try:
        CLOCK["now"] = NOW
        runtime = qa.app.state.runtime
        username, password, owner = qa.provision("r9f")
        csrf = qa.login(username, password)
        trip_id = _new_trip(qa, csrf)
        _fixture(runtime, owner, trip_id)
        before = write_counts(runtime, owner, uuid.UUID(trip_id))
        _turn(qa, csrf, trip_id, "这趟我喜欢拍红砖老建筑，两段路加起来最多走 20 分钟。帮我记住。")

        # 第一次询问只返回建议
        first = _turn(qa, csrf, trip_id, "现在 19 点，我在河岸。返程之前还够去哪儿逛一会？先别动行程。")
        assert "我会选车站旧楼" in first["text"]
        assert first["text"].endswith("以上只是建议，行程未改。")
        _assert_read_only(before, write_counts(runtime, owner, uuid.UUID(trip_id)))

        # 修改锁定返程时间为 19:15，下一次必须重新计算，不能沿用旧兜底
        with runtime.engine.begin() as conn:
            bind_user(conn, owner, runtime.environment)
            row = conn.execute(
                text(
                    "SELECT revision, status, known_fen, unknown_slots, remaining_fen, payload "
                    "FROM app.plan_versions WHERE trip_id = :trip ORDER BY revision DESC LIMIT 1"
                ),
                {"trip": uuid.UUID(trip_id)},
            ).mappings().one()
            payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
            payload = dict(payload)
            changed = False
            for activity in payload["activities"]:
                if activity.get("locked"):
                    activity["start"] = "19:15"
                    activity["end"] = "19:45"
                    changed = True
            assert changed
            new_revision = int(row["revision"]) + 1
            conn.execute(
                text(
                    "INSERT INTO app.plan_versions "
                    "(environment, trip_id, revision, owner_id, status, known_fen, unknown_slots, remaining_fen, payload) "
                    "VALUES (:env, :trip, :rev, :owner, :status, :known, CAST(:unknown AS jsonb), :remaining, CAST(:payload AS jsonb))"
                ),
                {
                    "env": runtime.environment,
                    "trip": uuid.UUID(trip_id),
                    "rev": new_revision,
                    "owner": owner,
                    "status": row["status"],
                    "known": row["known_fen"],
                    "unknown": json.dumps(row["unknown_slots"]),
                    "remaining": row["remaining_fen"],
                    "payload": json.dumps(payload, ensure_ascii=False),
                },
            )
            conn.execute(
                text("UPDATE app.trips SET revision = :rev WHERE id = :trip"),
                {"rev": new_revision, "trip": uuid.UUID(trip_id)},
            )
        shifted = write_counts(runtime, owner, uuid.UUID(trip_id))
        assert shifted["plan_revision"] == new_revision

        rec = plan_route(runtime, owner, uuid.UUID(trip_id), start=NOW, locked_at=datetime(2026, 10, 4, 19, 15, tzinfo=ZONE), buffer_min=15, as_of=NOW)
        assert rec["status"] == "no_fit"
        assert rec["choices"] == []
        assert any(item["label"] == "车站旧楼" and item["reason"] == "return_conflict" for item in rec["skipped"])
        assert any(item["label"] == "江畔看台" and item["reason"] == "return_conflict" for item in rec["skipped"])
        second = _turn(qa, csrf, trip_id, "现在 19 点，我在河岸。返程之前还够去哪儿逛一会？先别动行程。", first["thread_id"])
        assert "我会选车站旧楼" not in second["text"] and "我会选江畔看台" not in second["text"]
        assert "肯定赶得上" not in second["text"]
        assert "没有同时满足" in second["text"] and "赶不上最晚到站时刻" in second["text"]
        _assert_read_only(shifted, write_counts(runtime, owner, uuid.UUID(trip_id)))
        assert read_pending(runtime, str(owner), trip_id) == {}

        # 即使接着说“就这么定”，查询也不能擅自建提案或改正式计划
        third = _turn(qa, csrf, trip_id, "那就按这个来。", first["thread_id"])
        assert "proposal" not in third
        assert "journal_card" not in third
        _assert_read_only(shifted, write_counts(runtime, owner, uuid.UUID(trip_id)))
        assert read_pending(runtime, str(owner), trip_id) == {}
    finally:
        qa.close()
        CLOCK["now"] = datetime(2026, 10, 4, 16, 0, tzinfo=ZONE)
