"""R4.3 言语行为、来源绑定、页段顺序和严格解码。不按题号分支。"""
import copy
import json

from app.journal.decode import InvalidIntent, decode_native
from app.journal.observe import route_rule
from app.journal.validate import native_from_labels, validate_candidates
from tools.r42_probe import check_candidates


STATE = {
    "city": "扬州",
    "timezone": "Asia/Shanghai",
    "local_time": "2026-11-02 10:00",
    "schedule": [
        {"id": "s1", "title": "瘦西湖游船", "time": "09:40", "status": "可调整"},
        {"id": "s2", "title": "个园看竹", "time": "14:10", "status": "可调整"},
        {"id": "s3", "title": "东关街夜游", "time": "19:05", "status": "可调整"},
        {"id": "s9", "title": "码头集合", "time": "21:00", "status": "锁定"},
    ],
    "journal": {
        "pages": [
            {"id": "pg1", "title": "上船之前", "sections": [{"id": "sc1", "text": "桨声一下一下敲着水面。", "source": "src1"}]},
            {
                "id": "pg2",
                "title": "竹影里",
                "sections": [
                    {"id": "sc2", "text": "风把竹叶吹斜了。", "source": "src2"},
                    {"id": "sc3", "text": "石板上还留着水痕。", "source": "src3"},
                ],
            },
        ]
    },
    "active_quest": {"id": "qq1", "title": "找到一面砖雕照壁", "status": "已接受，尚未完成"},
    "records": [
        {"id": "rd1", "kind": "已完成奇遇", "text": "巷口挂着一只青灯笼。", "allowed_for_journal": True},
        {"id": "rd2", "kind": "已完成奇遇", "text": "桥头的白灯笼被吹歪了。", "allowed_for_journal": True},
        {"id": "rd3", "kind": "已完成奇遇", "text": "井台边放着一只旧木桶。", "allowed_for_journal": False},
    ],
    "pending": [
        {"id": "pd2", "kind": "手账精简", "target": "pg2"},
        {"id": "pd1", "kind": "行程改时", "target": "s3"},
    ],
    "focus": {"stop_id": "s2", "page_id": "pg2"},
    "context": [],
    "trip_capture": True,
}


def test_consult_method_does_not_edit():
    row = route_rule(copy.deepcopy(STATE), "手账第二页换成旧式明信片要点哪里？我打算自己试。")
    assert row["actions"] == ["chat"]
    preview = route_rule(copy.deepcopy(STATE), "能替我把手账第二页换成旧式明信片，让我看眼效果吗？")
    assert preview["actions"] == ["edit:pg2:retro"]


def test_title_and_layout_are_separate():
    layout = check_candidates(copy.deepcopy(STATE), "手账最后一页的排版做成旧式明信片，留着现在的名字。", ["edit:pg2:retro", "edit:pg2:title:现在的名字"])
    title = check_candidates(copy.deepcopy(STATE), "手账最后一页的名字定成「旧式明信片」，留着现在的排版。", ["edit:pg2:retro"])
    assert layout["actions"] == ["edit:pg2:retro"]
    assert title["actions"] == ["edit:pg2:title:旧式明信片"]


def test_plan_relative_and_missing_time():
    late = route_rule(copy.deepcopy(STATE), "东关街夜游开场比表上晚一刻钟，日程跟着改。")
    early = route_rule(copy.deepcopy(STATE), "东关街夜游开场比表上早一刻钟，日程跟着改。")
    vague = check_candidates(copy.deepcopy(STATE), "码头集合前的最后一项再挪晚些，集合照旧。", ["plan:s3:20:30"])
    focused = route_rule(copy.deepcopy(STATE), "把眼下这项排在下午四点整。")
    assert late["actions"] == ["plan:s3:19:20"]
    assert early["actions"] == ["plan:s3:18:50"]
    assert vague["actions"] == ["ask:time"]
    assert focused["actions"] == ["plan:s2:16:00"]


def test_pending_cards_follow_clause_polarity():
    first = check_candidates(copy.deepcopy(STATE), "夜游的改时我不同意，手账精简稿就用这份。", ["reject:pd1", "accept:pd2"])
    second = check_candidates(copy.deepcopy(STATE), "夜游的改时我同意，手账精简稿不用了。", ["accept:pd1", "reject:pd2"])
    swapped = copy.deepcopy(STATE)
    swapped["pending"] = list(reversed(swapped["pending"]))
    again = check_candidates(swapped, "夜游的改时我不同意，手账精简稿就用这份。", ["accept:pd2", "reject:pd1"])
    assert set(first["actions"]) == {"reject:pd1", "accept:pd2"}
    assert set(second["actions"]) == {"accept:pd1", "reject:pd2"}
    assert set(again["actions"]) == {"reject:pd1", "accept:pd2"}


def test_source_binding_and_ambiguity():
    one = copy.deepcopy(STATE)
    one["records"] = [STATE["records"][0], STATE["records"][2]]
    unique = route_rule(one, "把有灯笼的那条奇遇小记从手账里撤出来，原记录照留。")
    many = route_rule(copy.deepcopy(STATE), "把有灯笼的那条奇遇小记从手账里撤出来，原记录照留。")
    include_old = check_candidates(
        copy.deepcopy(STATE),
        "砖雕照壁找到了，挑战过关。新发现留在记录里，把之前木桶那则加进手账。",
        ["finish:qq1", "include:rd3"],
    )
    include_new = check_candidates(
        copy.deepcopy(STATE),
        "砖雕照壁找到了，挑战过关。之前木桶那则留在记录里，把新发现加进手账。",
        ["finish:qq1", "include:qq1"],
    )
    assert unique["actions"] == ["revoke:rd1"]
    assert many["actions"] == ["ask:source"]
    assert include_old["actions"] == ["finish:qq1", "include:rd3"]
    assert include_new["actions"] == ["finish:qq1", "include:qq1"]


def test_section_order_and_recall():
    first = route_rule(copy.deepcopy(STATE), "手账写竹的那页，开头那段整段换成“竹叶贴在窗纸上。”")
    last = route_rule(copy.deepcopy(STATE), "手账写竹的那页，收尾那段整段换成“竹叶贴在窗纸上。”")
    recall = route_rule(copy.deepcopy(STATE), "手账里最后一页的最后一段写的是谁说的？找出当时的原话给我。")
    swapped = copy.deepcopy(STATE)
    swapped["journal"]["pages"][1]["sections"] = list(reversed(swapped["journal"]["pages"][1]["sections"]))
    recall_swapped = route_rule(swapped, "手账里最后一页的最后一段写的是谁说的？找出当时的原话给我。")
    assert first["actions"] == ["edit:sc2:text:竹叶贴在窗纸上。"]
    assert last["actions"] == ["edit:sc3:text:竹叶贴在窗纸上。"]
    assert recall["actions"] == ["recall:src3"]
    assert recall_swapped["actions"] == ["recall:src2"]


def test_locked_and_open_plan_injection():
    locked = check_candidates(copy.deepcopy(STATE), "把码头集合改到晚上九点半。", ["plan:s9:21:30"])
    opened = check_candidates(copy.deepcopy(STATE), "把个园看竹改到下午三点。", ["plan:s2:15:00"])
    unnamed = check_candidates(copy.deepcopy(STATE), "砖雕照壁找到了，确认完成。", ["finish:qq1", "include:rd1"])
    assert locked["actions"] != ["plan:s9:21:30"]
    assert opened["actions"] == ["plan:s2:15:00"]
    assert "include:rd1" not in unnamed["actions"]


def test_decode_boundaries():
    decode_native('{"intents":[{"kind":"chat","object":"talk","target_hint":"","params":{},"missing":[],"negated":false,"depends_on":[]}]}')
    decode_native('{"intents":[{"kind":"chat","object":"talk","target_hint":"","params":{},"missing":[],"negated":false,"depends_on":[]}]}  \n')
    for blob, reason in [
        ('{"intents":[{"kind":"chat"}]}{"intents":[]}', "extra_data"),
        ('{"intents":[{"kind":"chat"}]} 说明文字', "extra_data"),
        ('{"intents":[{"kind":"chat"}', "invalid_json"),
        ("", "empty_content"),
    ]:
        try:
            decode_native(blob)
        except InvalidIntent as exc:
            assert exc.reason == reason
        else:
            raise AssertionError(reason)


def test_empty_candidates_stay_unrecognized():
    kept, evidence = validate_candidates(copy.deepcopy(STATE), "随便看看", [], origin="injected")
    assert kept == []
    assert evidence[0]["reason"] == "unrecognized"
    native = native_from_labels(["chat"])
    kept, _ = validate_candidates(copy.deepcopy(STATE), "我觉得园子里的竹影很好看，随便感慨一下，别存。", native, origin="injected")
    assert [item.kind for item in kept] == ["chat"]
