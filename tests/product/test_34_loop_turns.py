"""R8 伴侣入口。模拟模型只替换调用，请求仍走 /turns。"""
import os
import uuid

from tools.m11_r7_qa import QaApp, headers, write_counts


def _turn(qa: QaApp, csrf: str, trip_id: str, text: str, thread_id: str | None):
    body = {"text": text, "persona": "gentle", "trip_id": trip_id}
    if thread_id:
        body["thread_id"] = thread_id
    response = qa.client.post("/api/v1/turns", headers=headers(csrf), json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_loop_stays_off_by_default(monkeypatch):
    monkeypatch.delenv("TM_COMPANION_LOOP", raising=False)
    from app.agents.loop.bridge import loop_branch

    assert loop_branch("河岸散步想挪晚一些。", uuid.uuid4()) is False


def test_three_turns_and_journal_only(monkeypatch):
    monkeypatch.setenv("TM_COMPANION_LOOP", "1")
    monkeypatch.setenv("TM_COMPANION_LOOP_SIM", "1")
    qa = QaApp()
    try:
        username, password, owner_id = qa.provision("r8")
        csrf = qa.login(username, password)
        seed = qa.seed(csrf, owner_id)
        trip_id = seed["trip_id"]
        before = write_counts(qa.app.state.runtime, owner_id, uuid.UUID(trip_id))
        first = _turn(qa, csrf, trip_id, "河岸散步想挪晚一些。", None)
        assert first["branch"] == "loop"
        assert first["server_return"] is True
        assert "几点" in first["text"]
        assert "proposal" not in first
        second = _turn(qa, csrf, trip_id, "那就 19:26。", first["thread_id"])
        assert "19:25" in second["text"]
        assert "proposal" not in second
        third = _turn(qa, csrf, trip_id, "改到 19:15 吧。另外把窗台薄荷收进手账，重新做一本。", first["thread_id"])
        assert third.get("proposal")
        assert third.get("journal_card")
        plan = qa.client.get(f"/api/v1/trips/{trip_id}/plan").json()
        walk = next(item for item in plan["plan"]["activities"] if item["name"] == "河岸散步")
        assert walk["start"] == "18:00"
        mid = write_counts(qa.app.state.runtime, owner_id, uuid.UUID(trip_id))
        assert mid["books"] == before["books"]
        assert mid["grants"] == before["grants"]
        rejected = qa.client.post(
            f"/api/v1/proposals/{third['proposal']['proposal_id']}/decisions",
            headers={**headers(csrf), "If-Match": f"\"{third['proposal']['base_revision']}\""},
            json={
                "decision": "reject",
                "base_revision": third["proposal"]["base_revision"],
                "preview_ref": third["proposal"]["preview_ref"],
            },
        )
        assert rejected.status_code == 200, rejected.text
        accept_key = uuid.uuid4().hex
        accepted = qa.client.post(
            f"/api/v1/trips/{trip_id}/loop-journal/{third['journal_card']['card_id']}/decisions",
            headers=headers(csrf, accept_key),
            json={"decision": "accept"},
        )
        assert accepted.status_code == 200, accepted.text
        replay = qa.client.post(
            f"/api/v1/trips/{trip_id}/loop-journal/{third['journal_card']['card_id']}/decisions",
            headers=headers(csrf, accept_key),
            json={"decision": "accept"},
        )
        assert replay.status_code == 200
        other = qa.client.post(
            f"/api/v1/trips/{trip_id}/loop-journal/{third['journal_card']['card_id']}/decisions",
            headers=headers(csrf),
            json={"decision": "accept"},
        )
        assert other.status_code == 409 and other.json()["error"]["code"] == "ALREADY_DECIDED"
        plan = qa.client.get(f"/api/v1/trips/{trip_id}/plan").json()
        walk = next(item for item in plan["plan"]["activities"] if item["name"] == "河岸散步")
        assert walk["start"] == "18:00"
        after = write_counts(qa.app.state.runtime, owner_id, uuid.UUID(trip_id))
        assert after["grants"] == before["grants"] + 1
        assert after["books"] == before["books"] + 1
        assert after["plan_revision"] == before["plan_revision"]
    finally:
        qa.close()
        os.environ.pop("TM_COMPANION_LOOP", None)
        os.environ.pop("TM_COMPANION_LOOP_SIM", None)
