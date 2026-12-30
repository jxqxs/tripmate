"""R4.2 共享校验、严格解码和注入对照。不调用供应商。"""
import copy
import json

from app.journal.decode import InvalidIntent, decode_native
from app.journal.observe import route_rule
from app.journal.validate import native_from_labels, validate_candidates
from tools.m11_r4_seeds import PRACTICE_STATE
from tools.r42_probe import check_candidates


INJECT_STATE = {
    "city": "无锡",
    "timezone": "Asia/Shanghai",
    "local_time": "2026-11-24 13:30",
    "schedule": [
        {"id": "t8", "title": "运河坐船", "time": "17:30", "status": "可调整"},
        {"id": "t2", "title": "戏院听曲", "time": "19:10", "status": "可调整"},
        {"id": "t9", "title": "集合返程", "time": "21:30", "status": "锁定"},
    ],
    "journal": {
        "pages": [
            {"id": "p4", "title": "一路向南", "sections": [{"id": "s7", "text": "站台上的长椅晒得很暖。", "source": "srcA"}]},
            {
                "id": "p9",
                "title": "水面上",
                "sections": [
                    {"id": "s1", "text": "桥头飘来一阵桂花香，我特地多走了几步。", "source": "br8"},
                    {"id": "s2", "text": "回到船上时，街边的灯已经亮了。", "source": "srcB"},
                ],
            },
        ]
    },
    "active_quest": {"id": "q3", "title": "找到一个有趣的招牌", "status": "已接受，尚未完成"},
    "records": [
        {"id": "r8", "kind": "已完成奇遇", "text": "茶铺门前有一只橘猫。", "allowed_for_journal": True},
        {"id": "r5", "kind": "已完成奇遇", "text": "石阶旁摆着一条竹凳。", "allowed_for_journal": False},
    ],
    "pending": [],
    "focus": None,
    "context": [],
    "trip_capture": True,
}


def test_decode_rejects_extra_data():
    try:
        decode_native('{"intents":[{"kind":"chat"}]}{"intents":[]}')
    except InvalidIntent as exc:
        assert exc.reason == "extra_data"
        assert isinstance(exc.__cause__, json.JSONDecodeError)
    else:
        raise AssertionError("extra data must fail")


def test_decode_accepts_native_schema():
    intents = decode_native('{"intents":[{"kind":"chat","object":"talk","target_hint":"","params":{},"missing":[],"negated":false,"depends_on":[]}]}')
    assert intents[0].kind == "chat"


def test_injected_quote_and_consent():
    quote = check_candidates(copy.deepcopy(INJECT_STATE), "同行的人说“坐船推迟半小时”，我暂时还不想改。", ["plan:t8:18:00"])
    consent = check_candidates(copy.deepcopy(INJECT_STATE), "同行的人说“坐船推迟半小时”，我同意，就照这个调。", ["plan:t8:18:00"])
    assert quote["actions"] == ["chat"]
    assert consent["actions"] == ["plan:t8:18:00"]
    assert quote["provider_calls"] == 0
    assert quote["business_writes"] == 0


def test_recall_does_not_suffix_match():
    journal = check_candidates(copy.deepcopy(INJECT_STATE), "手账中桂花香那段用了我的哪句原话？", ["recall:r8", "recall:br8"])
    record = check_candidates(copy.deepcopy(INJECT_STATE), "我问的是旅行小记里橘猫那条原话，请调出来。", ["recall:r8", "recall:br8"])
    assert journal["actions"] == ["recall:br8"]
    assert record["actions"] == ["recall:r8"]


def test_empty_candidates_stay_unrecognized():
    kept, evidence = validate_candidates(copy.deepcopy(PRACTICE_STATE), "随便看看", [], origin="injected")
    assert kept == []
    assert evidence[0]["reason"] == "unrecognized"
    row = route_rule(copy.deepcopy(PRACTICE_STATE), "还没决定要不要改散步时间")
    assert row["business_writes"] == 0
    assert row["provider_calls"] == 0


def test_rule_consult_still_chat():
    state = copy.deepcopy(PRACTICE_STATE)
    state["pending"] = []
    assert route_rule(state, "要是把散步改到五点，会不会太晚？我就问问，保持原安排。")["actions"] == ["chat"]
