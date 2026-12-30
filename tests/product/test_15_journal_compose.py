"""多段手账：片段拆分、润色和 compose v3 入库。"""
import os
import uuid

from fastapi.testclient import TestClient

from app.ai.transport import FixtureTransport
from app.journal.service import _one_local, _sanitize_compose, _split_local
from app.main import create_app
from app.services.accounts import provision_user


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["TM_STAGE"] = "M10"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def test_one_local_keeps_short_line():
    fields = _one_local("苏州河很美。")
    assert fields["title"] == "苏州河"
    assert "写轻了" in fields["content"]
    assert "苏州" in "".join(fields["keywords"])


def test_split_local_by_place_shift():
    parsed = _split_local("今天去了苏州河，沿着河边走了很久。后来在桥边买了杯咖啡，坐着发了一会儿呆。")
    assert len(parsed["sections"]) >= 2
    assert parsed["sections"][0]["importance"] == "primary"
    joined = "".join(item["originalText"] for item in parsed["sections"])
    assert "苏州河" in joined
    assert "咖啡" in joined


def test_sanitize_v3_drops_base64_and_keeps_lock():
    raw = {
        "version": 3,
        "pack": "herb",
        "pageTitle": "在上海，慢一点",
        "shuffle": 1,
        "sections": [
            {
                "id": "section_01",
                "originalText": "苏州河很美",
                "title": "苏州河",
                "content": "很美。落到纸上，还是觉得这两个字写轻了。",
                "photoIds": ["data:image/png;base64,xxxx", "photo_01"],
                "layout": "photo_left",
                "locked": True,
                "x": 46,
                "y": 58,
                "w": 652,
                "h": 760,
                "a": -2.6,
            }
        ],
    }
    out = _sanitize_compose(raw, ["photo_01"])
    assert out is not None
    assert out["version"] == 3
    assert out["pageTitle"] == "在上海，慢一点"
    assert out["sections"][0]["photoIds"] == ["photo_01"]
    assert out["sections"][0]["locked"] is True
    assert out["sections"][0]["x"] == 46.0
    assert "plan" not in out
    assert _sanitize_compose({"version": 1}, []) is None


def test_sanitize_v3_keeps_page_plan_and_scene_fields():
    raw = {
        "version": 3,
        "pack": "herb",
        "pageTitle": "沿着河",
        "plan": "walk",
        "header": "press",
        "sections": [
            {
                "id": "section_01",
                "originalText": "苏州河很美",
                "title": "沿着河",
                "content": "沿着河走了好久。",
                "photoIds": [],
                "layout": "letter",
                "style": "pencil",
                "frame": "collage",
                "motif": "river",
                "hints": ["苏州河和桥", "太长的提示会被截成十二个字啊"],
                "x": 10,
                "y": 10,
                "w": 100,
                "h": 100,
                "a": 0,
            }
        ],
    }
    out = _sanitize_compose(raw, [])
    assert out is not None
    assert out["plan"] == "walk"
    assert out["header"] == "press"
    assert out["sections"][0]["style"] == "pencil"
    assert out["sections"][0]["frame"] == "collage"
    assert out["sections"][0]["motif"] == "river"
    assert out["sections"][0]["hints"][0] == "苏州河和桥"
    assert len(out["sections"][0]["hints"][1]) == 12
    dropped = _sanitize_compose({**raw, "plan": "letter"}, [])
    assert dropped is not None
    assert "plan" not in dropped


def test_create_journal_persists_sections():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        username = f"jv3-{uuid.uuid4().hex[:8]}"
        provision_user(app.state.runtime.engine, username, "jia-pass")
        with TestClient(app) as client:
            session = client.post("/api/v1/sessions", json={"username": username, "password": "jia-pass"})
            assert session.status_code == 200, session.text
            csrf = session.json()["csrf_token"]
            headers = {"X-CSRF-Token": csrf, "Idempotency-Key": uuid.uuid4().hex}
            created = client.post(
                "/api/v1/journals",
                headers=headers,
                json={
                    "original_note": "苏州河很美\n\n在桥边喝了杯咖啡",
                    "template": "paper",
                    "compose": {
                        "version": 3,
                        "pack": "tide",
                        "pageTitle": "在上海，慢一点",
                        "sections": [
                            {
                                "id": "section_01",
                                "originalText": "苏州河很美",
                                "title": "苏州河",
                                "content": "很美。落到纸上，还是觉得这两个字写轻了。",
                                "layout": "banner",
                                "importance": "primary",
                                "locked": True,
                                "photoIds": [],
                            },
                            {
                                "id": "section_02",
                                "originalText": "在桥边喝了杯咖啡",
                                "title": "桥边小憩",
                                "content": "一杯咖啡，给这段旅程添了一个小小的停顿。",
                                "layout": "torn_paper_note",
                                "importance": "secondary",
                                "locked": False,
                                "photoIds": [],
                            },
                        ],
                    },
                },
            )
            assert created.status_code == 201, created.text
            body = created.json()
            compose = body["compose"]
            assert compose["version"] == 3
            assert len(compose["sections"]) == 2
            assert compose["sections"][0]["locked"] is True
            assert compose["sections"][0]["title"] == "苏州河"
            reopened = client.get(f"/api/v1/journals/{body['journal_id']}")
            assert reopened.status_code == 200
            assert reopened.json()["compose"]["pageTitle"] == "在上海，慢一点"
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()
