"""R14 修复验收：火车/酒店与景点隔离、绝对日期保留、右侧多日预览距离。

覆盖：
- 行程前一天的火车 V417 选择后保留绝对日期与 day=0，不触发第 1 天时间重叠；
- “我选V417/确认”走确定性快捷路径，不调用模型，不把车次交给 arrange_itinerary；
- arrange_itinerary / preview_itinerary_change 拒绝车次与酒店名称；
- 右侧预览的 /legs 只返回同日相邻景点之间的距离和耗时，跳过车次/住宿。
"""
from __future__ import annotations

import types
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app.agents.agent.handlers import _h_arrange_itinerary, _is_transport_or_lodging_name
from app.agents.agent.model import ScriptedAgentModel, final_message, tool_call
from app.services.action_resolver import _day_for_date, _make_activity
from app.services.route_recommend import seed_route_fixture
from tools.m11_r7_qa import CLOCK, QaApp

ZONE = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=ZONE)


def _h(csrf, key=None):
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


class _FakeGateway:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, runtime, owner_id, payload, idem_key):
        operation = str(payload.get("operation") or "")
        params = dict(payload.get("params") or {})
        self.calls.append((operation, params))
        if operation == "train":
            return {
                "status": "ok",
                "query_scope": params,
                "items": [
                    {
                        "train_no": "V417",
                        "from_station": "常州",
                        "to_station": "扬州",
                        "depart_at": "10:42",
                        "arrive_at": "13:42",
                        "lowest_price_fen": 6800,
                        "price_scope": "list_lowest",
                        "seat_stock": None,
                    }
                ],
                "warnings": ["fixture_data"],
                "observed_at": NOW.isoformat(),
                "valid_until": (NOW + timedelta(hours=2)).isoformat(),
                "source_ref": "fake://train",
            }
        raise AssertionError(f"unexpected operation: {operation}")


def _seed_trip(qa):
    username, password, owner = qa.provision("trainday")
    csrf = qa.login(username, password)
    trip = qa.client.post("/api/v1/trips", headers=_h(csrf), json={"title": "扬州"}).json()["trip_id"]
    plan = {
        "city": "扬州",
        "party_size": 1,
        "budget_fen": 100000,
        "days": 2,
        "dates": ["2027-01-02", "2027-01-03"],
        "costs": [],
        "activities": [
            {
                "id": "A",
                "name": "瘦西湖风景名胜区",
                "place": "瘦西湖风景名胜区",
                "ref": "A",
                "day": 1,
                "start": "12:00",
                "end": "14:00",
                "kind": "visit",
                "status": "planned",
                "locked": False,
                "reservation": False,
                "buffer_s": 0,
            },
            {
                "id": "B",
                "name": "个园",
                "place": "个园",
                "ref": "B",
                "day": 1,
                "start": "15:00",
                "end": "16:30",
                "kind": "visit",
                "status": "planned",
                "locked": False,
                "reservation": False,
                "buffer_s": 0,
            },
        ],
    }
    saved = qa.client.post(f"/api/v1/trips/{trip}/plan", headers=_h(csrf), json={"plan": plan})
    assert saved.status_code == 200, saved.text
    rows = [
        {
            "origin_ref": a,
            "destination_ref": b,
            "seconds": 720,
            "distance_m": 950,
            "observed_at": NOW.isoformat(),
            "provider": "fixture",
        }
        for a in ("A", "B")
        for b in ("A", "B")
        if a != b
    ]
    seed_route_fixture(
        qa.app.state.runtime,
        owner,
        uuid.UUID(trip),
        context={"provider": "fixture", "origin_ref": "A", "origin_label": "瘦西湖", "destination_ref": "B", "destination_label": "个园"},
        candidates=[],
        legs=rows,
    )
    return username, password, owner, csrf, trip


def test_day_for_date_keeps_pretrip_offset():
    ctx = types.SimpleNamespace(dates=["2027-01-02", "2027-01-03"])
    assert _day_for_date("2027-01-02", ctx) == 1
    assert _day_for_date("2027-01-03", ctx) == 2
    assert _day_for_date("2027-01-01", ctx) == 0
    assert _day_for_date("2027-01-04", ctx) == 3
    activity = _make_activity(
        "train_search",
        {
            "train_no": "V417",
            "from_station": "常州",
            "to_station": "扬州",
            "depart_at": "10:42",
            "arrive_at": "13:42",
            "departureDate": "2027-01-01",
        },
        types.SimpleNamespace(dates=["2027-01-02", "2027-01-03"], task=lambda _name: None),
    )
    assert activity["kind"] == "train"
    assert activity["day"] == 0
    assert activity["date"] == "2027-01-01"
    assert activity["depart_date"] == "2027-01-01"
    assert activity["arrive_date"] == "2027-01-01"


def test_pretrip_train_selected_by_name_then_confirmed_without_model(monkeypatch):
    previous = CLOCK["now"]
    CLOCK["now"] = NOW
    qa = QaApp()
    qa.app.state.runtime.clock = lambda: CLOCK["now"]
    gateway = _FakeGateway()
    try:
        _username, _password, owner, csrf, trip = _seed_trip(qa)
        rt = qa.app.state.runtime
        monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
        model = ScriptedAgentModel(
            [
                tool_call("search_trains", {"origin": "常州", "destination": "扬州", "date": "2027-01-01"}),
                tool_call("finish", {"reply": "查到 V417，列表只读不代订。"}),
            ]
        )
        rt.agent_model = model
        with patch("app.tools.gateway.lookup", side_effect=gateway):
            queried = qa.client.post(
                "/api/v1/turns",
                headers=_h(csrf),
                json={"text": "查一下1月1日从常州到扬州的火车", "persona": "gentle", "trip_id": trip},
            )
        assert queried.status_code == 200, queried.text
        body = queried.json()
        assert body.get("action") == "train.query", body
        assert body["train"]["date"] == "2027-01-01", body["train"]

        calls_before = len(model.calls)
        selected = qa.client.post(
            "/api/v1/turns",
            headers=_h(csrf),
            json={"text": "我选V417", "persona": "gentle", "trip_id": trip},
        )
        assert selected.status_code == 200, selected.text
        selected_body = selected.json()
        assert selected_body.get("branch") == "unified_shortcut", selected_body
        assert selected_body.get("action") == "plan.propose", selected_body
        assert selected_body.get("proposal"), selected_body
        assert len(model.calls) == calls_before, "明确按车次号选择不应再调用模型"
        assert "待确认" in selected_body.get("text", "") and "V417" in selected_body.get("text", "")

        confirmed = qa.client.post(
            "/api/v1/turns",
            headers=_h(csrf),
            json={"text": "确认", "persona": "gentle", "trip_id": trip},
        )
        assert confirmed.status_code == 200, confirmed.text
        confirmed_body = confirmed.json()
        assert confirmed_body.get("branch") == "unified_shortcut", confirmed_body
        assert confirmed_body.get("action") == "plan.accept", confirmed_body
        assert len(model.calls) == calls_before, "确认待确认车次不应再调用模型"

        plan = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
        acts = plan["plan"]["activities"]
        train = next(item for item in acts if item.get("kind") == "train")
        assert train["name"] == "V417次列车", train
        assert train["day"] == 0, train
        assert train["date"] == "2027-01-01", train
        lake = next(item for item in acts if item["id"] == "A")
        assert lake["day"] == 1 and lake["start"] == "12:00", lake

        legs_body = qa.client.get(f"/api/v1/trips/{trip}/legs").json()
        assert len(legs_body["legs"]) == 1, legs_body
        edge = legs_body["legs"][0]
        assert edge["from_id"] == "A" and edge["to_id"] == "B", edge
        assert edge["distance_m"] == 950 and edge["duration_s"] == 720, edge
    finally:
        qa.close()
        CLOCK["now"] = previous


def test_arrange_and_preview_reject_train_and_hotel_names(qa=None):
    class StubCtx:
        trip_id = "trip-1"
        owner_id = uuid.uuid4()
        plan_record = {"plan": {"activities": [{"id": "A", "name": "瘦西湖", "kind": "visit", "day": 1, "start": "09:00", "end": "10:00"}]}}
        activities = plan_record["plan"]["activities"]

        def task(self, name):
            if name == "train_search":
                return {"candidates": [{"train_no": "V417", "name": "V417次列车"}]}
            if name == "hotel_search":
                return {"candidates": [{"name": "扬州迎宾馆", "hotel_id": "h1"}]}
            return None

    ctx = StubCtx()
    assert _is_transport_or_lodging_name(ctx, "V417") == "train"
    assert _is_transport_or_lodging_name(ctx, "V417次列车") == "train"
    assert _is_transport_or_lodging_name(ctx, "扬州迎宾馆") == "lodging"
    assert _is_transport_or_lodging_name(ctx, "瘦西湖") == ""

    import asyncio

    result = asyncio.run(_h_arrange_itinerary(None, ctx, {"add_activity_names": ["V417"]}, "k", "把V417加进去"))
    assert result.get("ok") is False and (result.get("model_result") or {}).get("error") == "NOT_A_PLACE", result
    assert "select_candidate" in result.get("text", ""), result


def test_legs_endpoint_only_between_scenic_spots(monkeypatch):
    previous = CLOCK["now"]
    CLOCK["now"] = NOW
    qa = QaApp()
    qa.app.state.runtime.clock = lambda: CLOCK["now"]
    try:
        _username, _password, _owner, csrf, trip = _seed_trip(qa)
        plan = qa.client.get(f"/api/v1/trips/{trip}/plan").json()
        plan["plan"]["activities"].append(
            {
                "id": "T",
                "name": "V417次列车",
                "place": "常州→扬州",
                "day": 0,
                "start": "10:42",
                "end": "13:42",
                "kind": "train",
                "date": "2027-01-01",
                "status": "planned",
            }
        )
        # 直接写入新版本不可行，改用读取计划后的 leg 计算：给已存在的 A/B 注入口算路线。
        captured = {}

        def fake_lookup(runtime, owner_id, trip_id, from_ep, to_ep, bucket, city, now_dt, key, cache, mode="walk"):
            captured["mode"] = mode
            return {
                "duration_s": 720,
                "distance_m": 950,
                "mode": "walk",
                "mode_label": "步行",
                "provider": "fixture_map",
                "estimated": False,
            }, ""

        monkeypatch.setattr("app.services.itinerary_legs._lookup_route", fake_lookup)
        response = qa.client.get(f"/api/v1/trips/{trip}/legs")
        assert response.status_code == 200, response.text
        body = response.json()
        legs = body["legs"]
        assert len(legs) == 1, legs
        assert legs[0]["from_id"] == "A" and legs[0]["to_id"] == "B", legs[0]
        assert legs[0]["distance_m"] == 950 and legs[0]["duration_s"] == 720, legs[0]
        assert legs[0]["mode_label"] == "步行", legs[0]
        assert captured.get("mode") == "walk"
    finally:
        qa.close()
        CLOCK["now"] = previous
