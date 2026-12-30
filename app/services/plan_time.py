"""旅行时区下的活动起止时间。预览、提交和校验共用这一套计算。"""
from __future__ import annotations


def clock_minutes(value: str) -> int:
    parts = str(value or "00:00").split(":")
    hour = int(parts[0] or 0)
    minute = int(parts[1] or 0) if len(parts) > 1 else 0
    return hour * 60 + minute


def format_clock(total: int) -> str:
    total = int(total) % 1440
    return f"{total // 60:02d}:{total % 60:02d}"


def activity_span(item: dict) -> tuple[int, int, int]:
    day = int(item.get("day") or 1)
    start = clock_minutes(str(item.get("start") or "00:00"))
    end_raw = str(item.get("end") or item.get("start") or "00:00")
    end = clock_minutes(end_raw)
    end_day = int(item.get("end_day") or day)
    start_abs = (day - 1) * 1440 + start
    end_abs = (end_day - 1) * 1440 + end
    if end_abs < start_abs and end_day == day:
        end_abs = start_abs
    return start_abs, end_abs, max(0, end_abs - start_abs)


def shift_activity(item: dict, new_start: str) -> dict:
    """保持原时长，点事件两端一起改。跨日时写明 end_day。"""
    day = int(item.get("day") or 1)
    _start_abs, _end_abs, duration = activity_span(item)
    start_m = clock_minutes(new_start)
    end_total = start_m + duration
    item["start"] = format_clock(start_m)
    item["end"] = format_clock(end_total)
    extra = end_total // 1440
    if extra:
        item["end_day"] = day + extra
    elif duration and start_m + duration < 1440:
        item["end_day"] = day
    elif str(item.get("end") or "") == str(item.get("start") or ""):
        item.pop("end_day", None)
    return item


def _sort_day(item: dict) -> int:
    raw = item.get("day")
    if raw in (None, ""):
        return 1
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 1


def sort_activities(activities: list[dict]) -> list[dict]:
    return sorted(
        list(activities or []),
        key=lambda item: (
            _sort_day(item),
            clock_minutes(str(item.get("start") or "00:00")),
            str(item.get("id") or ""),
        ),
    )


def same_day_inverted(item: dict) -> bool:
    day = int(item.get("day") or 1)
    end_day = int(item.get("end_day") or day)
    if end_day != day:
        return False
    return clock_minutes(str(item.get("end") or item.get("start") or "00:00")) < clock_minutes(str(item.get("start") or "00:00"))


def overlaps_locked(candidate: dict, moved_id: str) -> bool:
    moved = next((item for item in candidate.get("activities") or [] if item.get("id") == moved_id), None)
    if not moved:
        return False
    start_a, end_a, duration = activity_span(moved)
    if duration <= 0:
        end_a = start_a
    for item in candidate.get("activities") or []:
        if item.get("id") == moved_id or item.get("status") == "cancelled":
            continue
        if not (item.get("locked") or item.get("reservation")):
            continue
        start_b, end_b, _dur = activity_span(item)
        if start_a < max(end_b, start_b + 1) and start_b < max(end_a, start_a + 1) and int(item.get("day") or 1) == int(moved.get("day") or 1):
            return True
        if start_a < end_b and start_b < max(end_a, start_a + 1):
            return True
    return False
