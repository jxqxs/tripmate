"""R4 只读观察：练习样本、规则外发为零、观察期间不写业务。"""
import copy
import json
from pathlib import Path

from app.core import net
from app.journal.observe import route_model, route_rule
from tools.m11_r4_seeds import PRACTICE_STATE

ROOT = Path(__file__).resolve().parents[2]


def test_practice_pending_rule():
    before = net.external_requests
    result = route_rule(copy.deepcopy(PRACTICE_STATE), "散步不用改了，手账精简稿就按你说的来")
    assert result["provider_calls"] == 0
    assert result["business_writes"] == 0
    assert result["state_loaded"] is True
    assert result["source"] == "rule"
    assert result["fallback"] is False
    assert result["trace_ref"]
    assert set(result["actions"]) == {"reject:d1", "accept:d2"}
    assert net.external_requests == before


def test_practice_plan_and_chat_are_read_only():
    plan = route_rule(copy.deepcopy(PRACTICE_STATE), "把城墙散步改到16:40")
    chat = route_rule(copy.deepcopy(PRACTICE_STATE), "还没决定要不要改散步时间")
    vague = route_rule(copy.deepcopy(PRACTICE_STATE), "刚才那个给我改了")
    assert plan["actions"] == ["plan:a1:16:40"]
    assert chat["actions"] == ["chat"]
    undecided = route_rule(copy.deepcopy(PRACTICE_STATE), "还没决定要不要改散步时间")
    assert undecided["actions"] == ["chat"]
    assert vague["actions"] == ["ask:target"]
    for row in (plan, chat, vague):
        assert row["business_writes"] == 0
        assert row["provider_calls"] == 0
        assert row["state_loaded"] is True


def test_n48_rule_observe_matches_reference():
    rows = [json.loads(line) for line in (ROOT / "tests" / "fixtures" / "n48-reference.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    from tools.m11_r4_seeds import seed_state

    failed = []
    for row in rows:
        observed = route_rule(seed_state(row["seed"]), row["query"])
        if observed["provider_calls"] != 0 or observed["business_writes"] != 0 or not observed["state_loaded"]:
            failed.append((row["id"], "isolation", observed))
            continue
        if sorted(observed["actions"]) != sorted(row["expected"]):
            failed.append((row["id"], observed["actions"], row["expected"]))
    assert failed == []


def test_route_only_does_not_need_case_id():
    result = route_rule({"city": "南京", "schedule": [], "pending": []}, "你好")
    assert "id" not in result
    assert result["business_writes"] == 0
