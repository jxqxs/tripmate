"""V3-4：成书结果带引用，行程依据可按 details 回取原话。"""
import os
import uuid

from fastapi.testclient import TestClient

from app.ai.transport import FixtureTransport
from app.main import create_app
from app.services.accounts import provision_user


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["TM_STAGE"] = "M11"
    env["TM_PROFILE"] = "fixture"
    env["TM_ENVIRONMENT"] = "fixture"
    return env


def _headers(csrf: str, key: str | None = None) -> dict[str, str]:
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex}


def test_book_refs_can_recall_quotes_for_evidence():
    app = create_app(env=_env(), use_dotenv=False, transport=FixtureTransport())
    try:
        username = f"read-{uuid.uuid4().hex[:8]}"
        provision_user(app.state.runtime.engine, username, "jia-pass")
        client = TestClient(app)
        session = client.post("/api/v1/sessions", json={"username": username, "password": "jia-pass"})
        csrf = session.json()["csrf_token"]
        trip_id = client.post("/api/v1/trips", headers=_headers(csrf), json={"title": "苏州河一日"}).json()["trip_id"]
        made = client.post(
            f"/api/v1/trips/{trip_id}/journal/book",
            headers=_headers(csrf),
            json={"text": "苏州河很美。给这趟旅行做本手账", "may_generate": True},
        )
        assert made.status_code == 200, made.text
        refs = made.json()["book"]["pages"][0]["refs"]
        assert refs == ["m1"]
        details = client.get(f"/api/v1/trips/{trip_id}/journal/moments", params={"view": "details", "ids": ",".join(refs)})
        assert details.status_code == 200, details.text
        assert "苏州河很美" in details.json()["items"][0]["quote"]
        all_details = client.get(f"/api/v1/trips/{trip_id}/journal/moments", params={"view": "details"})
        assert all_details.status_code == 200, all_details.text
        assert all_details.json()["items"][0]["quote"]
        reread = client.get(f"/api/v1/journals/{made.json()['journal_id']}")
        assert reread.status_code == 200, reread.text
        assert reread.json()["book"]["pages"][0]["compose"]["sections"][0]["photoIds"] == []
    finally:
        app.state.runtime.pool.close()
        app.state.runtime.engine.dispose()
