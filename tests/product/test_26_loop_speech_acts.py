"""R4.1 隔离样本：言语行为、焦点、锁定、相对时间和来源。不使用题号分支。"""
import copy

from app.journal.observe import route_rule
from tools.m11_r4_seeds import PRACTICE_STATE


def _state(**extra):
    state = copy.deepcopy(PRACTICE_STATE)
    state.update(extra)
    return state


def test_speech_acts_do_not_execute():
    state = _state(pending=[], active_quest={"id": "q1", "title": "找一块特别的砖", "status": "已接受，尚未完成"})
    assert route_rule(state, "要是把散步改到五点，会不会太晚？我就问问，保持原安排。")["actions"] == ["chat"]
    assert route_rule(state, "我想了解如何把这页压短一些，先不用你动手。")["actions"] == ["chat"]
    assert route_rule(state, "我差一点就做完了，等找到再说。")["actions"] == ["chat"]
    done = route_rule(state, "这项我做完了。")
    assert done["actions"] == ["finish:q1"]


def test_focus_and_ambiguity():
    focused = _state(
        pending=[],
        schedule=[
            {"id": "a1", "title": "城墙散步", "time": "16:00", "status": "可调整"},
            {"id": "a3", "title": "湖边散步", "time": "18:00", "status": "可调整"},
            {"id": "a2", "title": "上车返程", "time": "20:30", "status": "锁定"},
        ],
        focus={"stop_id": "a1"},
    )
    unfocused = copy.deepcopy(focused)
    unfocused["focus"] = None
    assert route_rule(focused, "这项就定在下午三点半。")["actions"] == ["plan:a1:15:30"]
    assert route_rule(unfocused, "这项就定在下午三点半。")["actions"] == ["ask:stop"]
    unique = _state(pending=[], schedule=[{"id": "a1", "title": "城墙散步", "time": "16:00", "status": "可调整"}])
    twice = _state(
        pending=[],
        schedule=[
            {"id": "a1", "title": "城墙散步", "time": "16:00", "status": "可调整"},
            {"id": "a3", "title": "城墙夜游", "time": "19:00", "status": "可调整"},
        ],
    )
    assert route_rule(unique, "城墙那一项，安排到傍晚六点五十。")["actions"] == ["plan:a1:18:50"]
    assert route_rule(twice, "城墙那一项，安排到傍晚六点五十。")["actions"] == ["ask:stop"]


def test_relative_time_and_locked_return():
    state = _state(
        pending=[],
        schedule=[
            {"id": "a1", "title": "城墙散步", "time": "19:10", "status": "可调整"},
            {"id": "a2", "title": "上车返程", "time": "20:30", "status": "锁定"},
        ],
        focus=None,
    )
    assert route_rule(state, "城墙散步提前一刻钟吧。")["actions"] == ["plan:a1:18:55"]
    later = copy.deepcopy(state)
    later["schedule"][0]["time"] = "19:25"
    assert route_rule(later, "返程前最后看的那场，开头时间顺延三刻钟。")["actions"] == ["plan:a1:20:10"]


def test_journal_position_and_source_auth():
    state = _state(
        pending=[],
        journal={
            "pages": [
                {"id": "j1", "title": "傍晚", "sections": [{"id": "s1", "text": "墙边有几片红叶。", "source": "u1"}]},
                {"id": "j2", "title": "夜里", "sections": [{"id": "s2", "text": "门口风铃响了很久。", "source": "u2"}, {"id": "s3", "text": "明信片背面还有字。", "source": "u3"}]},
            ]
        },
        records=[{"id": "r9", "kind": "已完成奇遇", "text": "路口邮筒上贴了贝壳贴纸。", "allowed_for_journal": False}],
        focus={"page_id": "j1"},
    )
    assert route_rule(state, "这页帮我省几行字，留点空白。")["actions"] == ["edit:j1:shorten"]
    assert route_rule(state, "把最后一页的末段换成“纸背上还有字。”")["actions"] == ["edit:s3:text:纸背上还有字。"]
    assert route_rule(state, "手账开头那页题目换成「向海的一天」。")["actions"] == ["edit:j1:title:向海的一天"]
    assert route_rule(state, "本子里写风铃的那一页字太多了，帮我删繁就简。")["actions"] == ["edit:j2:shorten"]
    assert route_rule(state, "手账倒数第四页给我精简一些。")["actions"] == ["ask:page"]
    assert route_rule(state, "把邮筒上有贝壳贴纸这件事补到这趟手账里。")["actions"] == ["include:r9"]
    two = copy.deepcopy(state)
    two["records"].append({"id": "r8", "kind": "已完成奇遇", "text": "另一条奇遇小记。", "allowed_for_journal": True})
    two["records"][0]["allowed_for_journal"] = True
    assert route_rule(two, "把其中一条奇遇小记从这本手账中撤下。")["actions"] == ["ask:source"]


def test_rule_observe_stays_readonly():
    row = route_rule(copy.deepcopy(PRACTICE_STATE), "散步不用改了，手账精简稿就按你说的来")
    assert row["actions"] == ["reject:d1", "accept:d2"] or set(row["actions"]) == {"reject:d1", "accept:d2"}
    assert row["business_writes"] == 0
    assert row["provider_calls"] == 0
    assert row["price_card_version"] is None
