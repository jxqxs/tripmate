"""R9 Part A：自然小记、双卡状态、追问清理与成书失败恢复。"""
from __future__ import annotations

import json
import uuid

from app.services.pending_cards import read_pending
from app.services.trips import TripError
from tools.m11_r7_qa import MINT_NATURAL, QaApp, headers, write_counts


def _use_loop(monkeypatch):
    monkeypatch.setenv("TM_COMPANION_LOOP", "1")
    monkeypatch.setenv("TM_COMPANION_LOOP_SIM", "1")


def _turn(qa: QaApp, csrf: str, trip_id: str, text: str, thread_id: str | None = None) -> dict:
    body = {"text": text, "persona": "gentle", "trip_id": trip_id}
    if thread_id:
        body["thread_id"] = thread_id
    response = qa.client.post("/api/v1/turns", headers=headers(csrf), json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _three_turns(qa: QaApp, csrf: str, owner: uuid.UUID, trip_id: str):
    first = _turn(qa, csrf, trip_id, "河岸散步想挪晚一些。")
    assert first["action"] == "plan.ask" and "几点" in first["text"]
    runtime = qa.app.state.runtime
    assert read_pending(runtime, str(owner), trip_id).get("ask") == "time"
    second = _turn(qa, csrf, trip_id, "那就 19:26。", first["thread_id"])
    assert "19:25" in second["text"] and "proposal" not in second
    third = _turn(qa, csrf, trip_id, "改到 19:15 吧。另外把窗台薄荷收进手账，重新做一本。", first["thread_id"])
    assert third.get("proposal") and third.get("journal_card")
    return first, third


def _reject_proposal(qa: QaApp, csrf: str, proposal: dict) -> None:
    rejected = qa.client.post(
        f"/api/v1/proposals/{proposal['proposal_id']}/decisions",
        headers={**headers(csrf), "If-Match": f'"{proposal["base_revision"]}"'},
        json={"decision": "reject", "base_revision": proposal["base_revision"], "preview_ref": proposal["preview_ref"]},
    )
    assert rejected.status_code == 200, rejected.text


def test_r9_natural_mint_dual_cards_reload_and_records_backlink(monkeypatch):
    _use_loop(monkeypatch)
    qa = QaApp()
    try:
        username, password, owner = qa.provision("r9p")
        csrf = qa.login(username, password)
        seed = qa.seed(csrf, owner, mint_text=MINT_NATURAL)
        trip_id = seed["trip_id"]
        quest_id = seed["quest_id"]
        runtime = qa.app.state.runtime
        before = write_counts(runtime, owner, uuid.UUID(trip_id))

        _, third = _three_turns(qa, csrf, owner, trip_id)
        pending = read_pending(runtime, str(owner), trip_id)
        assert pending.get("proposal") and pending.get("journal_card")
        assert "ask" not in pending and "spoken" not in pending
        # 刷新/重连后两张卡都还在
        listed = qa.client.get(f"/api/v1/trips/{trip_id}/pending-cards", headers=headers(csrf)).json()
        assert listed.get("proposal", {}).get("proposal_id") == third["proposal"]["proposal_id"]
        assert listed.get("journal_card", {}).get("card_id") == third["journal_card"]["card_id"]
        assert listed.get("journal_card", {}).get("grant_done") is not True
        # 出现双卡时业务增量只有待确认提案，计划/授权/书不变
        middle = write_counts(runtime, owner, uuid.UUID(trip_id))
        assert middle["plan_revision"] == before["plan_revision"]
        assert middle["grants"] == before["grants"] and middle["books"] == before["books"]

        # 先拒绝改期卡，手账卡必须保留
        proposal = third["proposal"]
        rejected = qa.client.post(
            f"/api/v1/proposals/{proposal['proposal_id']}/decisions",
            headers={**headers(csrf), "If-Match": f'"{proposal["base_revision"]}"'},
            json={"decision": "reject", "base_revision": proposal["base_revision"], "preview_ref": proposal["preview_ref"]},
        )
        assert rejected.status_code == 200, rejected.text
        after_reject = read_pending(runtime, str(owner), trip_id)
        assert "proposal" not in after_reject and after_reject.get("journal_card")
        assert "ask" not in after_reject
        listed_after = qa.client.get(f"/api/v1/trips/{trip_id}/pending-cards", headers=headers(csrf)).json()
        assert "proposal" not in listed_after and listed_after.get("journal_card", {}).get("card_id")

        # 重登后手账卡状态一致，旧请求不能把计划改回去
        csrf2 = qa.login(username, password)
        relisted = qa.client.get(f"/api/v1/trips/{trip_id}/pending-cards", headers=headers(csrf2)).json()
        assert relisted.get("journal_card", {}).get("card_id") == third["journal_card"]["card_id"]
        plan_mid = qa.client.get(f"/api/v1/trips/{trip_id}/plan", headers=headers(csrf2)).json()
        walk_mid = next(item for item in plan_mid["plan"]["activities"] if item["name"] == "河岸散步")
        assert walk_mid["start"] == "18:00"

        accept_key = uuid.uuid4().hex
        accepted = qa.client.post(
            f"/api/v1/trips/{trip_id}/loop-journal/{third['journal_card']['card_id']}/decisions",
            headers=headers(csrf2, accept_key),
            json={"decision": "accept"},
        )
        assert accepted.status_code == 200, accepted.text
        journal_id = accepted.json()["journal_id"]
        assert qa.client.get(f"/api/v1/trips/{trip_id}/pending-cards", headers=headers(csrf2)).json() == {}
        replay = qa.client.post(
            f"/api/v1/trips/{trip_id}/loop-journal/{third['journal_card']['card_id']}/decisions",
            headers=headers(csrf2, accept_key),
            json={"decision": "accept"},
        )
        assert replay.status_code == 200 and replay.json()["journal_id"] == journal_id
        after = write_counts(runtime, owner, uuid.UUID(trip_id))
        assert after["plan_revision"] == before["plan_revision"]
        assert after["grants"] == before["grants"] + 1
        assert after["books"] == before["books"] + 1
        plan_after = qa.client.get(f"/api/v1/trips/{trip_id}/plan", headers=headers(csrf2)).json()
        walk = next(item for item in plan_after["plan"]["activities"] if item["name"] == "河岸散步")
        assert walk["start"] == "18:00"

        # 书页真实包含自然小记，不出现旧占位句；标题/段标题/正文不机械重复
        journal = qa.client.get(f"/api/v1/journals/{journal_id}", headers=headers(csrf2)).json()
        raw_book = json.dumps(journal["book"], ensure_ascii=False)
        assert MINT_NATURAL in raw_book and "还没授权" not in raw_book and "窗台上有一盆薄荷" not in raw_book
        target_page = None
        target_section = None
        for page in journal["book"]["pages"]:
            for section in (page.get("compose") or {}).get("sections") or []:
                if section.get("content") == MINT_NATURAL:
                    target_page = page
                    target_section = section
        assert target_page is not None and target_section is not None
        page_title = target_page["title"]
        section_title = target_section["title"]
        assert len(page_title) >= 4 and page_title in MINT_NATURAL
        assert "。" not in page_title and page_title != MINT_NATURAL
        assert section_title and section_title != page_title and section_title != MINT_NATURAL
        caption = target_section.get("caption") or ""
        assert caption != MINT_NATURAL and caption != page_title
        hints = target_section.get("hints") or []
        assert all(item not in {page_title, MINT_NATURAL} for item in hints)

        # 原话、版本、source、发生日期/记录时间分开
        moments = qa.client.get(f"/api/v1/trips/{trip_id}/journal/moments", headers=headers(csrf2)).json()["items"]
        mint = next(item for item in moments if item.get("quote") == MINT_NATURAL)
        assert mint["source"] == "quest" and mint["source_ref"] == quest_id
        assert int(mint["version"]) >= 1
        assert "occurred_on" in mint and "recorded_at" in mint
        assert mint["recorded_at"] and "created_at" in mint
        # 记录页回跳到对应手账页段，并保留发生日期和记录时间
        records = qa.client.get(f"/api/v1/trips/{trip_id}/records", headers=headers(csrf2)).json()["items"]
        quest_row = next(item for item in records if item["kind"] == "quest" and item["id"] == quest_id)
        assert quest_row["in_journal"] is True and quest_row["text"] == MINT_NATURAL
        fragment = quest_row.get("fragment") or {}
        assert fragment.get("journal_id") == journal_id
        assert fragment.get("page_id") == target_page["page_id"]
        assert fragment.get("section_id")
        moment_row = next(item for item in records if item["kind"] == "moment" and item.get("text") == MINT_NATURAL)
        assert moment_row["occurred_on"] == mint["occurred_on"]
        assert moment_row["recorded_at"] == mint["recorded_at"]
    finally:
        qa.close()


def test_r9_ask_expiration_casual_time_and_real_time_answer(monkeypatch):
    _use_loop(monkeypatch)
    qa = QaApp()
    try:
        username, password, owner = qa.provision("r9q")
        csrf = qa.login(username, password)
        seed = qa.seed(csrf, owner, mint_text=MINT_NATURAL)
        trip_id = seed["trip_id"]
        runtime = qa.app.state.runtime
        before = write_counts(runtime, owner, uuid.UUID(trip_id))

        # 仍在等待时间的真追问：单回 19:15 继续原目标，并清理 ask
        first = _turn(qa, csrf, trip_id, "河岸散步想挪晚一些。")
        assert first["action"] == "plan.ask"
        assert read_pending(runtime, str(owner), trip_id).get("ask") == "time"
        second = _turn(qa, csrf, trip_id, "19:15", first["thread_id"])
        assert second.get("proposal") and "19:15" in second["text"]
        pending = read_pending(runtime, str(owner), trip_id)
        assert pending.get("proposal") and "ask" not in pending and "spoken" not in pending
        listed = qa.client.get(f"/api/v1/trips/{trip_id}/pending-cards", headers=headers(csrf)).json()
        assert listed.get("proposal") and "ask" not in listed

        # 重登后发“昨晚 19:40 刚到酒店，只是说说”：不得绑定已结束改期，也不新建提案
        username2, password2, owner2 = qa.provision("r9q2")
        csrf2 = qa.login(username2, password2)
        seed2 = qa.seed(csrf2, owner2, mint_text=MINT_NATURAL)
        trip2 = seed2["trip_id"]
        before2 = write_counts(runtime, owner2, uuid.UUID(trip2))
        ask = _turn(qa, csrf2, trip2, "河岸散步想挪晚一些。")
        assert ask["action"] == "plan.ask"
        assert read_pending(runtime, str(owner2), trip2).get("ask") == "time"
        csrf3 = qa.login(username2, password2)
        casual = _turn(qa, csrf3, trip2, "我昨晚 19:40 刚到酒店，只是说说，别改行程。")
        assert casual["action"] == "chat"
        assert "没有改" in casual["text"] and "只是聊聊" in casual["text"]
        cleared = read_pending(runtime, str(owner2), trip2)
        assert "ask" not in cleared and "proposal" not in cleared and "journal_card" not in cleared
        listed2 = qa.client.get(f"/api/v1/trips/{trip2}/pending-cards", headers=headers(csrf3)).json()
        assert "ask" not in listed2 and "proposal" not in listed2
        assert write_counts(runtime, owner2, uuid.UUID(trip2)) == before2
        plan = qa.client.get(f"/api/v1/trips/{trip2}/plan", headers=headers(csrf3)).json()
        walk = next(item for item in plan["plan"]["activities"] if item["name"] == "河岸散步")
        assert walk["start"] == "18:00"
        # 原本第一趟也未被误改
        assert write_counts(runtime, owner, uuid.UUID(trip_id))["plan_revision"] == before["plan_revision"]
    finally:
        qa.close()


def test_r9_book_failed_recovery_replay_and_revoked_source(monkeypatch):
    _use_loop(monkeypatch)
    import app.agents.loop.confirm as confirm

    qa = QaApp()
    try:
        username, password, owner = qa.provision("r9r")
        csrf = qa.login(username, password)
        seed = qa.seed(csrf, owner, mint_text=MINT_NATURAL)
        trip_id = seed["trip_id"]
        runtime = qa.app.state.runtime
        _, third = _three_turns(qa, csrf, owner, trip_id)
        card_id = third["journal_card"]["card_id"]
        _reject_proposal(qa, csrf, third["proposal"])
        before = write_counts(runtime, owner, uuid.UUID(trip_id))

        original = confirm.generate_book
        state = {"failed": False}

        async def flaky_generate(*args, **kwargs):
            if not state["failed"]:
                state["failed"] = True
                raise TripError(502, "BOOK_FAILED", retryable=False)
            return await original(*args, **kwargs)

        monkeypatch.setattr(confirm, "generate_book", flaky_generate)
        fail_key = uuid.uuid4().hex
        failed = qa.client.post(
            f"/api/v1/trips/{trip_id}/loop-journal/{card_id}/decisions",
            headers=headers(csrf, fail_key),
            json={"decision": "accept"},
        )
        assert failed.status_code == 502, failed.text
        assert failed.json()["error"]["code"] == "BOOK_FAILED"
        assert failed.json()["error"]["retryable"] is False
        failed_counts = write_counts(runtime, owner, uuid.UUID(trip_id))
        assert failed_counts["grants"] == before["grants"] + 1
        assert failed_counts["books"] == before["books"]
        raw_failed = read_pending(runtime, str(owner), trip_id)
        card = raw_failed.get("journal_card") or {}
        assert card.get("grant_done") is True and "ask" not in raw_failed
        assert card.get("book_failed", {}).get("code") == "BOOK_FAILED"
        assert card.get("book_failed", {}).get("auto_retry") is False
        assert card.get("book_failed", {}).get("message") == "已加入素材，手账还没生成"
        # 刷新后恢复失败态与用户恢复入口
        listed = qa.client.get(f"/api/v1/trips/{trip_id}/pending-cards", headers=headers(csrf)).json()
        shown = listed.get("journal_card") or {}
        assert shown.get("grant_done") is True
        assert shown.get("book_failed", {}).get("message") == "已加入素材，手账还没生成"

        # 用户主动重试：只增加一版新书，不重复授权
        retry_key = uuid.uuid4().hex
        retried = qa.client.post(
            f"/api/v1/trips/{trip_id}/loop-journal/{card_id}/decisions",
            headers=headers(csrf, retry_key),
            json={"decision": "accept"},
        )
        assert retried.status_code == 200, retried.text
        after = write_counts(runtime, owner, uuid.UUID(trip_id))
        assert after["grants"] == failed_counts["grants"]
        assert after["books"] == failed_counts["books"] + 1
        assert after["plan_revision"] == before["plan_revision"]
        assert qa.client.get(f"/api/v1/trips/{trip_id}/pending-cards", headers=headers(csrf)).json() == {}
        # 同一成功键重放不增加书；旧失败键重放被拒，也不增加书
        replay = qa.client.post(
            f"/api/v1/trips/{trip_id}/loop-journal/{card_id}/decisions",
            headers=headers(csrf, retry_key),
            json={"decision": "accept"},
        )
        assert replay.status_code == 200 and replay.json()["journal_id"] == retried.json()["journal_id"]
        old_replay = qa.client.post(
            f"/api/v1/trips/{trip_id}/loop-journal/{card_id}/decisions",
            headers=headers(csrf, fail_key),
            json={"decision": "accept"},
        )
        assert old_replay.status_code == 409
        assert write_counts(runtime, owner, uuid.UUID(trip_id))["books"] == after["books"]

        # 另一趟：授权后成书失败；随后撤回授权，再重试/重放不得重建
        username2, password2, owner2 = qa.provision("r9r2")
        csrf2 = qa.login(username2, password2)
        seed2 = qa.seed(csrf2, owner2, mint_text=MINT_NATURAL)
        trip2 = seed2["trip_id"]
        quest2 = seed2["quest_id"]
        runtime = qa.app.state.runtime
        _, third2 = _three_turns(qa, csrf2, owner2, trip2)
        card2 = third2["journal_card"]["card_id"]
        _reject_proposal(qa, csrf2, third2["proposal"])
        before2 = write_counts(runtime, owner2, uuid.UUID(trip2))

        async def always_fail(*args, **kwargs):
            raise TripError(503, "BOOK_FAILED", retryable=False)

        monkeypatch.setattr(confirm, "generate_book", always_fail)
        failed2 = qa.client.post(
            f"/api/v1/trips/{trip2}/loop-journal/{card2}/decisions",
            headers=headers(csrf2, uuid.uuid4().hex),
            json={"decision": "accept"},
        )
        assert failed2.status_code == 503
        mid = write_counts(runtime, owner2, uuid.UUID(trip2))
        assert mid["grants"] == before2["grants"] + 1 and mid["books"] == before2["books"]
        revoked = qa.client.post(f"/api/v1/quests/{quest2}/materials/revoke", headers=headers(csrf2))
        assert revoked.status_code == 200, revoked.text
        blocked = qa.client.post(
            f"/api/v1/trips/{trip2}/loop-journal/{card2}/decisions",
            headers=headers(csrf2, uuid.uuid4().hex),
            json={"decision": "accept"},
        )
        assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "SOURCE_CHANGED"
        assert write_counts(runtime, owner2, uuid.UUID(trip2))["books"] == before2["books"]
        assert "journal_card" not in (read_pending(runtime, str(owner2), trip2) or {})
        replay_blocked = qa.client.post(
            f"/api/v1/trips/{trip2}/loop-journal/{card2}/decisions",
            headers=headers(csrf2, uuid.uuid4().hex),
            json={"decision": "accept"},
        )
        assert replay_blocked.status_code == 404
        assert write_counts(runtime, owner2, uuid.UUID(trip2))["books"] == before2["books"]
    finally:
        qa.close()
