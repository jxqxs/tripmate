from __future__ import annotations
import json, uuid
from datetime import datetime
from zoneinfo import ZoneInfo
import pytest
from app.agents.agent.model import ScriptedAgentModel, final_message, tool_call
from app.services.route_recommend import seed_route_fixture
from tools.m11_r7_qa import CLOCK, QaApp

ZONE = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=ZONE)

def _h(csrf, key=None):
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}

@pytest.fixture
def qa():
    previous = CLOCK["now"]
    CLOCK["now"] = NOW
    app = QaApp()
    app.app.state.runtime.clock = lambda: CLOCK["now"]
    try:
        yield app
    finally:
        app.close()
        CLOCK["now"] = previous

def test_arrange_tool_then_preview(qa, monkeypatch):
    username, password, owner = qa.provision("arrtool")
    csrf = qa.login(username, password)
    trip = qa.client.post("/api/v1/trips", headers=_h(csrf), json={"title": "扬州"}).json()["trip_id"]
    plan = {
        "city": "青禾市", "party_size": 1, "budget_fen": 100000,
        "days": 2, "dates": ["2027-01-02", "2027-01-03"], "costs": [],
        "activities": [
            {"id": "A", "name": "个园", "place": "个园", "ref": "A", "day": 1, "start": "09:00", "end": "10:30", "kind": "visit", "status": "planned", "locked": False, "reservation": False, "buffer_s": 0},
            {"id": "B", "name": "东关街", "place": "东关街", "ref": "B", "day": 1, "start": "11:30", "end": "13:00", "kind": "visit", "status": "planned", "locked": False, "reservation": False, "buffer_s": 0},
            {"id": "C", "name": "瘦西湖", "place": "瘦西湖", "ref": "C", "day": 2, "start": "09:00", "end": "11:00", "kind": "visit", "status": "planned", "locked": False, "reservation": False, "buffer_s": 0},
            {"id": "R", "name": "返程发车", "place": "返程", "ref": "R", "day": 2, "start": "20:30", "end": "20:30", "kind": "return", "status": "confirmed", "locked": True, "reservation": False, "buffer_s": 900},
        ],
    }
    r = qa.client.post(f"/api/v1/trips/{trip}/plan", headers=_h(csrf), json={"plan": plan})
    assert r.status_code == 200, r.text
    refs = ["A", "B", "C", "R", "place_a", "station_b"]
    # 距离矩阵：何园离个园/东关街近，大明寺离瘦西湖近
    legs = {
        ("A", "B"): 600, ("B", "C"): 1800, ("C", "R"): 1200,
    }
    for a in refs:
        for b in refs:
            if a == b: continue
            legs.setdefault((a, b), 2400)
    for other in ("A", "B"):
        for a, b in [(other, "place_a"), ("place_a", other)]:
            legs[(a, b)] = 300
    for a, b in [("C", "station_b"), ("station_b", "C"), ("station_b", "R"), ("R", "station_b"), ("A", "station_b"), ("station_b", "A"), ("B", "station_b"), ("station_b", "B")]:
        legs[(a, b)] = 300 if "C" in (a, b) or "R" in (a, b) else 1500
    legs[("place_a", "C")] = legs[("C", "place_a")] = 1800
    rows = [{"origin_ref": a, "destination_ref": b, "seconds": int(v), "distance_m": 2000, "observed_at": NOW.isoformat(), "provider": "fixture"} for (a, b), v in legs.items()]
    seed_route_fixture(qa.app.state.runtime, owner, uuid.UUID(trip), context={"provider": "fixture", "origin_ref": "A", "origin_label": "个园", "destination_ref": "R", "destination_label": "返程"}, candidates=[], legs=rows)
    rt = qa.app.state.runtime
    prompts: list[str] = []

    def fake_replan(text):
        prompts.append(text)
        return ""  # 模拟模型输出不合法，走确定性路线感知兜底

    rt.replan_model = fake_replan  # 触发自动重排
    monkeypatch.setenv("TM_AGENT_TOOL_LOOP", "1")
    model = ScriptedAgentModel([
        tool_call("arrange_itinerary", {"add_activity_names": ["听雨桥", "青禾站"]}),
        tool_call("preview_itinerary_change", {"action": "add", "activity_names": ["听雨桥", "青禾站"], "policy": "reflow"}),
        final_message("已把听雨桥和青禾站智能安排进行程，确认后生效。"),
    ])
    rt.agent_model = model
    resp = qa.client.post("/api/v1/turns", headers=_h(csrf), json={"text": "我想把听雨桥和青禾站加进去", "persona": "gentle", "trip_id": trip})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body.get("action") == "plan.propose"
    proposal = body.get("proposal")
    assert proposal, body
    changes = (proposal.get("diff") or {}).get("changes") or []
    names = {c.get("name") for c in changes}
    assert {"听雨桥", "青禾站"}.issubset(names)
    # 验证两新增景点按路线分布到了不同日期
    days = {c.get("name"): c.get("day") for c in changes if c.get("name") in {"听雨桥", "青禾站"}}
    assert days == {"听雨桥": 1, "青禾站": 2}
    assert prompts and "两两通行耗时矩阵" in prompts[0]
    assert '"coords"' in prompts[0] and "->" in prompts[0]
