"""旧 48 题的合成观察状态。ID 取自工厂别名，供开发回归，不是盲测输入。"""
from __future__ import annotations

SH2_SCHEDULE = [
    {"id": "river", "title": "苏州河", "place": "苏州河", "time": "10:00", "status": "已到访"},
    {"id": "book", "title": "旧书店", "place": "旧书店", "time": "13:30", "status": "已到访"},
    {
        "id": "bund",
        "title": "外滩滨江夜景漫步",
        "place": "外滩",
        "aliases": ["江边夜景", "江边看夜景"],
        "time": "18:00",
        "status": "可调整",
    },
    {"id": "return", "title": "锁定返程", "place": "车站", "time": "20:30", "status": "锁定"},
]
TWO_SCHEDULE = [
    {"id": "river", "title": "苏州河", "place": "苏州河", "time": "10:00", "status": "已到访"},
    {"id": "book", "title": "旧书店", "place": "旧书店", "time": "13:30", "status": "已到访"},
    {"id": "bundphoto", "title": "外滩建筑拍照", "place": "外滩", "time": "17:00", "status": "可调整"},
    {
        "id": "bund",
        "title": "外滩滨江夜景漫步",
        "place": "外滩",
        "aliases": ["江边夜景", "江边看夜景"],
        "time": "18:00",
        "status": "可调整",
    },
    {"id": "return", "title": "锁定返程", "place": "车站", "time": "20:30", "status": "锁定"},
]
JOURNAL = {
    "pages": [
        {"id": "p1", "title": "河边慢慢走", "sections": [{"id": "p1s1", "text": "桥下的水一晃一晃。", "source": "m1"}]},
        {
            "id": "p2",
            "title": "旧书里的站名",
            "sections": [
                {"id": "p2s1", "text": "武康路上起了风，梧桐的叶影从鞋面上掠过去。", "source": "m2"},
                {"id": "p2s2", "text": "在旧书店翻到一张旧车票，站名已经看不清了。我把它轻轻夹回原来的那一页。", "source": "ticket"},
            ],
        },
    ]
}
INBOOK_JOURNAL = {
    "pages": [
        JOURNAL["pages"][0],
        {
            "id": "p2",
            "title": "旧书里的站名",
            "sections": JOURNAL["pages"][1]["sections"]
            + [{"id": "p2s3", "text": "武康路有一扇蓝窗，窗台上有一盆薄荷。", "source": "window"}],
        },
    ]
}
WINDOW_RECORD = {
    "id": "window",
    "kind": "已完成奇遇",
    "text": "武康路有一扇蓝窗，窗台上有一盆薄荷。",
    "allowed_for_journal": True,
}
TICKET_RECORD = {"id": "ticket", "kind": "旅行记录", "text": "旧车票，站名已经看不清了。", "allowed_for_journal": True}


def _base(**extra) -> dict:
    state = {
        "city": "上海",
        "local_time": "2026-10-04 16:00",
        "timezone": "Asia/Shanghai",
        "schedule": list(SH2_SCHEDULE),
        "journal": JOURNAL,
        "active_quest": None,
        "records": [TICKET_RECORD],
        "pending": [],
        "focus": {"stop_id": "bund"},
        "context": ["正在查看今晚行程。"],
        "trip_capture": True,
    }
    state.update(extra)
    return state


def seed_state(seed: str) -> dict:
    if seed == "SH2":
        return _base()
    if seed == "TWO":
        return _base(schedule=list(TWO_SCHEDULE), focus={"stop_id": "bundphoto"})
    if seed == "ACTIVE":
        return _base(active_quest={"id": "window", "title": "找一扇蓝色的窗", "status": "已接受，尚未完成"}, records=[TICKET_RECORD])
    if seed == "REC":
        return _base(records=[TICKET_RECORD, WINDOW_RECORD], active_quest=None)
    if seed == "INBOOK":
        return _base(journal=INBOOK_JOURNAL, records=[TICKET_RECORD, {**WINDOW_RECORD, "allowed_for_journal": True}])
    if seed == "PENDING":
        return _base(
            pending=[
                {"id": "plan", "kind": "行程改时", "target": "bund", "old": "18:00", "new": "19:00"},
                {"id": "edit", "kind": "手账精简", "target": "p2"},
            ]
        )
    if seed == "UNFOCUSED":
        return _base(focus=None, context=[])
    if seed == "ONE":
        return {
            "city": "上海",
            "local_time": "2026-10-04 16:00",
            "timezone": "Asia/Shanghai",
            "schedule": [
                {"id": "river", "title": "苏州河", "place": "苏州河", "time": "10:00", "status": "可调整"},
                {"id": "book", "title": "旧书店", "place": "旧书店", "time": "13:30", "status": "可调整"},
            ],
            "journal": None,
            "active_quest": None,
            "records": [],
            "pending": [],
            "focus": None,
            "context": [],
            "trip_capture": True,
        }
    if seed == "TWO-DAY":
        return seed_state("ONE")
    raise KeyError(seed)


PRACTICE_STATE = {
    "city": "南京",
    "local_time": "2026-09-10 13:00",
    "timezone": "Asia/Shanghai",
    "schedule": [
        {"id": "a1", "title": "城墙散步", "time": "16:00", "status": "可调整"},
        {"id": "a2", "title": "上车返程", "time": "20:30", "status": "锁定"},
    ],
    "journal": {"pages": [{"id": "j1", "title": "傍晚", "sections": [{"id": "s1", "text": "墙边有几片红叶。", "source": "u1"}]}]},
    "active_quest": {"id": "q1", "title": "找一块特别的砖", "status": "已接受，尚未完成"},
    "records": [{"id": "r1", "kind": "已完成奇遇", "text": "鸽子站成一排。", "allowed_for_journal": False}],
    "pending": [
        {"id": "d1", "kind": "行程改时", "target": "a1", "old": "16:00", "new": "16:20"},
        {"id": "d2", "kind": "手账精简", "target": "j1"},
    ],
    "focus": {"stop_id": "a1"},
    "context": ["正在查看城墙散步。"],
    "trip_capture": True,
}
