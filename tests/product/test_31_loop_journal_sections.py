"""R6 反例。页名不改段名，拆句与整段来源分开。"""
from app.journal.book import _local_patch
from app.journal.intent import parse_intent
from app.journal.moments import split_quotes


TICKET = "今天在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。"


def test_page_name_does_not_copy_onto_section_title():
    section = {"title": "梧桐", "content": "武康路上起了风，梧桐的叶影从鞋面上掠过去。"}
    patch = _local_patch("先把第二页的名字定成「复古明信片」，别换排版。", section)
    assert patch.get("page_title") == "复古明信片"
    assert "title" not in patch


def test_section_title_still_changes_when_asked():
    section = {"title": "梧桐", "content": "武康路上起了风。"}
    patch = _local_patch("把这段标题改成「叶影」。", section)
    assert patch.get("title") == "叶影"


def test_retry_include_does_not_replace_saved_observation():
    intent = parse_intent("重新试一次，把窗台薄荷这条放进手账，再重新做整本。")
    assert intent.include
    assert intent.generate
    assert intent.observation == ""


def test_mixed_finish_keeps_observation_clause():
    intent = parse_intent("蓝窗旁有一盆薄荷，挑战完成，也把这条收进手账。")
    assert intent.observation == "蓝窗旁有一盆薄荷。"


def test_event_seq_continues_after_process_restart(tmp_path, monkeypatch):
    import app.qa_events as qa

    monkeypatch.setenv("TM_QA_EVENTS", "1")
    monkeypatch.setattr(qa, "LOG", tmp_path / "events.ndjson")
    monkeypatch.setattr(qa, "_SEQ", 0)
    monkeypatch.setattr(qa, "_SEQ_READY", False)
    first = qa.emit("record", source="m3")
    qa._SEQ = 0
    qa._SEQ_READY = False
    second = qa.emit("read", source="m3")
    assert first and second
    assert second["seq"] == first["seq"] + 1
    assert qa.last_seq() == second["seq"]
    assert [row["seq"] for row in qa.read_since(first["seq"])] == [second["seq"]]


def test_ticket_sentence_still_splits_when_not_kept_whole():
    parts = split_quotes(TICKET)
    assert parts == [
        "今天在旧书店翻到一张旧车票，站名已经看不清了。",
        "我把它轻轻夹回原来的那一页。",
    ]
