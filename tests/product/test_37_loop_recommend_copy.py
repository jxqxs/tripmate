"""R10 concise recommendation headline and folded tradeoff copy."""
from __future__ import annotations

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from app.memory.preferences import save_preference
from app.services.route_recommend import plan_route, seed_route_fixture
from tests.product.test_36_loop_route_turns import CANDIDATES, CONTEXT, LEGS, NOW
from tools.m11_r7_qa import QaApp, headers, plan_body

ZONE = ZoneInfo("Asia/Shanghai")


def _setup():
    qa = QaApp()
    username, password, owner = qa.provision("r10copy")
    csrf = qa.login(username, password)
    trip_id = qa.client.post("/api/v1/trips", headers=headers(csrf), json={"title": "虚构河岸"}).json()["trip_id"]
    created = qa.client.post(
        f"/api/v1/trips/{trip_id}/plan",
        headers=headers(csrf),
        json={"plan": plan_body(travel=20, walk_id="w" + uuid.uuid4().hex[:8], return_id="r" + uuid.uuid4().hex[:8], swap=False)},
    )
    assert created.status_code == 200, created.text
    return qa, owner, uuid.UUID(trip_id)


def test_headline_first_sentence_and_folded_tradeoff():
    qa, owner, trip_id = _setup()
    try:
        runtime = qa.app.state.runtime
        seed_route_fixture(
            runtime,
            owner,
            trip_id,
            context=CONTEXT,
            candidates=CANDIDATES,
            legs=[{**leg, "observed_at": NOW.isoformat(), "provider": "fixture"} for leg in LEGS],
        )
        save_preference(runtime, owner, trip_id, "interest", "红砖老建筑")
        save_preference(runtime, owner, trip_id, "walk_max_min", 20)
        base = plan_route(runtime, owner, trip_id, start=NOW, locked_at=datetime(2026, 10, 4, 20, 30, tzinfo=ZONE), buffer_min=15, as_of=NOW)
        assert base["status"] == "ok"
        assert base["message"].split("。", 1)[0].endswith("我会选车站旧楼")
        assert "另外还可考虑" in base["why"]
        assert "未选：" in base["why"]
        assert "钟楼两段共走 23 分钟" in base["why"]
        limited = plan_route(
            runtime,
            owner,
            trip_id,
            start=NOW,
            locked_at=datetime(2026, 10, 4, 20, 30, tzinfo=ZONE),
            buffer_min=15,
            as_of=NOW,
            current_walk_max_min=10,
            current_interest="红砖老建筑",
        )
        assert limited["status"] == "ok"
        assert limited["choices"][0]["label"] == "江畔看台"
        assert limited["message"].split("。", 1)[0].endswith("我会选江畔看台")
        assert "给定路线中没有同时满足 10 分钟和红砖老建筑偏好的地点" in limited["why"]
        assert "红砖老建筑" in limited["message"]
    finally:
        qa.close()
