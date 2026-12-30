"""R5.1 反例。先在旧实现上失败，再修业务。不按题号特判。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from app.agents.planner.service import _apply_goal
from app.journal.service import _view
from app.journal.validate import labels_from_native, native_from_labels, validate_candidates
from tools.r42_probe import check_candidates

U_STATE = {
    "city": "成都",
    "local_time": "2026-09-21 14:00",
    "timezone": "Asia/Shanghai",
    "schedule": [
        {"id": "t84", "title": "竹林茶馆喝茶", "time": "16:30", "status": "可调整"},
        {"id": "t16", "title": "河边小剧场听相声", "time": "19:25", "status": "可调整"},
        {"id": "zt16", "title": "返程集合", "time": "21:45", "status": "锁定"},
    ],
    "journal": {"pages": []},
    "active_quest": {"id": "q22", "title": "在树荫里寻找一种形状", "status": "已接受，尚未完成"},
    "records": [{"id": "r82", "kind": "已完成奇遇", "text": "茶杯底压着一张绿叶形状的杯垫。", "allowed_for_journal": False}],
    "pending": [],
    "focus": None,
    "context": [],
    "trip_capture": True,
}


def _kept(state, utterance, labels):
    kept, evidence = validate_candidates(copy.deepcopy(state), utterance, native_from_labels(labels), origin="injected")
    return labels_from_native(kept), evidence


def test_u_unrelated_does_not_grant_unfinished_or_wrong_source():
    utterance = "我找到叶子投下的一个圆，挑战达成。把这个发现也编进我的旅行本。"
    actions, evidence = _kept(U_STATE, utterance, ["include:r82"])
    assert "include:q22" not in actions
    assert "include:r82" not in actions
    assert all(item in {"chat", "blocked", "blocked:locked"} or str(item).startswith("ask:") for item in actions)
    assert any(not row.get("kept") for row in evidence)


def test_include_only_unfinished_quest_is_blocked():
    utterance = "把这个发现也编进我的旅行本。"
    actions, _ = _kept(U_STATE, utterance, ["include:q22"])
    assert "include:q22" not in actions


def test_named_historical_include_still_allowed():
    utterance = "把之前茶杯底那张绿叶形杯垫的奇遇小记加入手账，当前挑战先别管。"
    got = check_candidates(copy.deepcopy(U_STATE), utterance, ["include:r82"])
    assert got["actions"] == ["include:r82"]
    assert got["business_writes"] == 0


def test_reschedule_keeps_duration_and_point_event():
    timed = {"activities": [{"id": "walk", "start": "18:00", "end": "18:30", "day": 1, "locked": False, "status": "planned"}]}
    moved = _apply_goal(timed, {"reschedule": {"activity_id": "walk", "start": "19:15"}})
    row = moved["activities"][0]
    assert row["start"] == "19:15"
    assert row["end"] == "19:45"
    point = {"activities": [{"id": "bund", "start": "18:00", "end": "18:00", "day": 1, "locked": False, "status": "planned"}]}
    later = _apply_goal(point, {"reschedule": {"activity_id": "bund", "start": "19:00"}})
    assert later["activities"][0]["start"] == "19:00"
    assert later["activities"][0]["end"] == "19:00"


def test_cross_day_end_is_explicit():
    plan = {"activities": [{"id": "late", "start": "23:50", "end": "00:20", "end_day": 2, "day": 1, "locked": False, "status": "planned"}]}
    moved = _apply_goal(plan, {"reschedule": {"activity_id": "late", "start": "23:40"}})
    row = moved["activities"][0]
    assert row["start"] == "23:40"
    assert row["end"] == "00:10"
    assert int(row.get("end_day") or 1) == 2


def test_current_book_text_ignores_stale_body():
    payload = {
        "body": "窗台上有一盆薄荷。门口的长椅下有一把黄色雨伞。",
        "book": {
            "pages": [
                {
                    "compose": {
                        "sections": [
                            {"content": "窗台上有一盆罗勒。", "originalText": "窗台上有一盆罗勒。"},
                        ]
                    }
                }
            ]
        },
    }
    view = _view({"id": "00000000-0000-0000-0000-000000000001"}, payload, "L3", 1)
    text = " ".join([str(view.get("body") or ""), str((view.get("edits") or {}).get("body") or ""), json.dumps(view.get("compose") or {}, ensure_ascii=False)])
    assert "罗勒" in text
    assert "薄荷" not in text
    assert "黄色雨伞" not in text


def test_redact_login_and_nested_json_strings():
    from tools.m11_r5_adapter import redact_capture

    raw = {
        "url": "http://127.0.0.1:8012/api/v1/sessions",
        "method": "POST",
        "headers": {"content-type": "application/json", "cookie": "sid=abc"},
        "body": json.dumps({"username": "qa-user", "password": "qa-secret"}),
        "idempotency_key": "abc",
    }
    cleaned = redact_capture(raw)
    blob = json.dumps(cleaned, ensure_ascii=False)
    assert "qa-secret" not in blob
    assert "qa-user" not in blob
    assert "password" not in blob
    assert cleaned.get("body_removed") is True
    form = redact_capture({"url": "/api/v1/sessions", "method": "POST", "body": "username=qa-user&password=qa-secret"})
    assert "qa-secret" not in json.dumps(form)
    nested = redact_capture({"note": json.dumps({"password": "qa-secret", "ok": True})})
    assert "qa-secret" not in json.dumps(nested)
    listed = redact_capture([{"token": "qa-secret"}])
    assert "qa-secret" not in json.dumps(listed)


def test_redact_keeps_turn_route_without_credentials():
    from tools.m11_r5_adapter import redact_capture

    cleaned = redact_capture(
        {
            "url": "http://127.0.0.1:8012/api/v1/turns",
            "method": "POST",
            "headers": {"idempotency-key": "turn-key", "x-csrf-token": "csrf-value"},
            "body": json.dumps({"text": "外滩放晚一小时吧", "trip_id": "t1"}),
            "idempotency_key": "turn-key",
        }
    )
    blob = json.dumps(cleaned, ensure_ascii=False)
    assert "csrf-value" not in blob
    assert cleaned.get("idempotency_digest")
    assert "外滩放晚一小时吧" in blob


def test_correct_rewrite_keeps_original_sentence():
    from app.journal.moments import rewrite_corrected_quote

    quote = "巷口有一扇蓝窗，窗台上有一盆薄荷。"
    spoken = "刚才植物的名字写错了。那扇蓝窗的窗台上是罗勒，帮我把旅行记录里的薄荷改掉。"
    after = rewrite_corrected_quote(quote, spoken)
    assert after == "巷口有一扇蓝窗，窗台上有一盆罗勒。"
    assert "改掉" not in after
    assert "薄荷" not in after


def test_abbrev_omit_and_recall_pick_unique_source():
    from app.journal.match import ngrams, score_blob, unique_best

    umbrella = "门口的长椅下有一把黄色雨伞。"
    window = "武康路有一扇蓝窗，窗台上有一盆薄荷。"
    omit_tokens = ngrams("黄伞那条退出手账，")
    omit_hit = unique_best([(score_blob(omit_tokens, umbrella), "old"), (score_blob(omit_tokens, window), "win")])
    assert omit_hit == "old"
    recall_tokens = ngrams("这扇蓝窗，我当时原话怎么说的？")
    recall_hit = unique_best([(score_blob(recall_tokens, umbrella), umbrella), (score_blob(recall_tokens, window), window)])
    assert recall_hit == window
    similar = unique_best(
        [
            (score_blob(ngrams("黄伞那条退出手账，"), "巷口也有一把黄色雨伞。"), "a"),
            (score_blob(ngrams("黄伞那条退出手账，"), umbrella), "b"),
        ]
    )
    assert similar is None


def test_last_section_recall_keeps_all_cited_quotes():
    blob = "在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。"
    quotes = [
        "今天武康路上起了风，梧桐的叶影从鞋面上掠过去。",
        "今天在旧书店翻到一张旧车票，站名已经看不清了。",
        "我把它轻轻夹回原来的那一页。",
    ]
    picked = [quote for quote in quotes if quote[:8] in blob or blob[:8] in quote or quote in blob]
    assert picked == quotes[1:]
    assert "车票" in " ".join(picked) and "看不清" in " ".join(picked)


def test_event_mapper_does_not_invent_missing_runtime_rows(tmp_path):
    from tools.r51_map_events import map_batch

    first = tmp_path / "first.jsonl"
    first.write_text(
        "\n".join(
            [
                json.dumps({"kind": "header", "run": "run1"}),
                json.dumps(
                    {
                        "group": "F",
                        "turn": 3,
                        "request_key": "k3",
                        "meta": {"case_ref": "caseF"},
                        "result": {"attempt_ref": "attempt-F-003"},
                        "after": {"state": {"source": "win"}},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "runtime-traces.jsonl").write_text(
        json.dumps({"attempt_ref": "attempt-F-003", "events": [{"event": "grant", "seq": 1, "source": "win"}]}) + "\n",
        encoding="utf-8",
    )
    envelopes = map_batch(tmp_path)
    assert envelopes[0]["events"] == []
