"""TripMate 时间与路程检查参考实现。只接受服务端规范化的单日快照。

纯计算，不联网，不生成提案，不提交。时间为当日本地零点起秒数，精度为秒。
给定访问顺序，按整分钟向后腾时间。跨日、重新排序与整趟优化交给上层。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Mapping

DAY = 86400


def hm(value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value, flags=re.ASCII):
        raise ValueError("INVALID_CLOCK")
    h, m = map(int, value.split(":"))
    return h * 3600 + m * 60


def clock(s: int) -> str:
    if type(s) is not int or not 0 <= s <= DAY:
        raise ValueError("OUTSIDE_DAY")
    return f"{s // 3600:02}:{s // 60 % 60:02}" + (f":{s % 60:02}" if s % 60 else "")


@dataclass(frozen=True)
class Stop:
    id: str
    name: str
    start: int
    end: int
    entry: str                      # 已核实的到达点标识
    exit: str                       # 火车行程的出发站与到达站可不同
    kind: str = "visit"             # visit / train / milestone / return
    locked: bool = False
    visited: bool = False
    reserved: bool = False
    buffer_s: int | None = None     # 在到达本站前，额外预留一次
    mode_in: str = "walk"
    opens: int = 0                  # 举例用单个时间窗，未知营业时间由外层标记
    closes: int = DAY

    @property
    def fixed(self):
        return self.locked or self.visited or self.reserved or self.kind in {"train", "return"}


@dataclass(frozen=True)
class Leg:
    duration_s: int
    valid_until: int                # 路线证据到期的绝对时间戳，示例用虚构时钟
    from_s: int = 0                 # 适用出发时段 [from_s,to_s)
    to_s: int = DAY
    source: str = "fixture"


# 生产层需按请求时段、交通方式等返回对应证据。示例每对地点仅给一段有效期。
Legs = Mapping[tuple[str, str, str], Leg]


@dataclass(frozen=True)
class Change:
    kind: str                       # add / remove / reschedule / resize / shift_after
    target: str = ""                # add 指定插在哪一站后，空串显式代表首位
    add: Stop | None = None
    start: int | None = None
    duration_s: int | None = None
    delta_s: int | None = None


@dataclass(frozen=True)
class Issue:
    code: str
    ids: tuple[str, ...]
    short_s: int | None = None      # 对相邻站，表示包括路程和预留在内的总缺口
    latest_start: int | None = None  # 仅表示左站受下一固定返程约束的局部上界


@dataclass(frozen=True)
class Delta:
    id: str
    old: tuple[int, int] | None
    new: tuple[int, int] | None
    reason: str


@dataclass(frozen=True)
class Result:
    state: str                      # timing_ok / blocked / unverified
    rows: tuple[Stop, ...]
    issues: tuple[Issue, ...]
    diff: tuple[Delta, ...]


def _validate(rows: tuple[Stop, ...]) -> None:
    if len({s.id for s in rows}) != len(rows):
        raise ValueError("DUPLICATE_ID")
    for s in rows:
        if not isinstance(s.id, str) or not s.id.strip() or s.kind not in {"visit", "milestone", "train", "return"}:
            raise ValueError("BAD_STOP")
        if not all(type(k) is bool for k in (s.locked, s.reserved, s.visited)):
            raise ValueError("BAD_STATUS")
        if any(type(t) is not int for t in (s.start, s.end, s.opens, s.closes)):
            raise ValueError("TIME_REQUIRED")
        if not (0 <= s.start < DAY and 0 <= s.end <= DAY and 0 <= s.opens < s.closes <= DAY):
            raise ValueError("CROSS_DAY_OR_INVALID_WINDOW")
        if s.end < s.start:
            raise ValueError("NEGATIVE_INTERVAL")
        if s.end == s.start and s.kind not in {"milestone", "return"}:
            raise ValueError("DURATION_REQUIRED")
        if s.buffer_s is not None and (type(s.buffer_s) is not int or s.buffer_s < 0):
            raise ValueError("INVALID_BUFFER")
        for place in (s.entry, s.exit):
            if not isinstance(place, str) or place != place.strip():
                raise ValueError("INVALID_POI_REF")


def _travel(a: Stop, b: Stop, legs: Legs, now: int) -> int | None:
    # 名称相同不证明同一地点。识别为同一真实进出点才允许免路程。
    if not a.exit or not b.entry:
        return None
    if a.exit == b.entry:
        return 0
    leg = legs.get((a.exit, b.entry, b.mode_in))
    if leg is None or not leg.source or any(type(v) is not int for v in
            (leg.duration_s, leg.valid_until, leg.from_s, leg.to_s)):
        return None
    if leg.valid_until <= now or not leg.from_s <= a.end < leg.to_s or leg.duration_s < 0:
        return None
    if leg.duration_s == 0 and leg.source != "legacy":
        return None
    return leg.duration_s


def _scan(rows: tuple[Stop, ...], legs: Legs, now: int) -> tuple[Issue, ...]:
    """完整检查指定日期的固定访问顺序。精确秒判定，不把证据缺失当零。"""
    _validate(rows)
    errors = []
    for s in rows:
        if s.start < s.opens or s.end > s.closes:
            errors.append(Issue("WINDOW_CONFLICT", (s.id,)))
    for a, b in zip(rows, rows[1:]):
        travel = _travel(a, b, legs, now)
        gap = b.start - a.end
        pair = (a.id, b.id)
        if travel is None:
            errors.append(Issue("ROUTE_UNKNOWN", pair))
        if b.buffer_s is None:
            errors.append(Issue("BUFFER_UNKNOWN", pair))
        known = travel is not None and b.buffer_s is not None
        need = (travel + b.buffer_s) if known else None
        short = max(0, need - gap) if known else None
        if b.start < a.start:
            errors.append(Issue("ORDER_CONFLICT", pair, short))
        elif gap < 0:
            errors.append(Issue("TIME_OVERLAP", pair, short))
        if known and short:
            if b.kind == "return":
                bound = b.start - need - (a.end - a.start)
                errors.append(Issue("RETURN_CONFLICT", pair, short,
                                    bound // 60 * 60 if bound >= 0 else None))
            elif gap >= 0:
                errors.append(Issue("TRAVEL_GAP_CONFLICT", pair, short))
    return tuple(errors)


def _apply(base: tuple[Stop, ...], op: Change) -> tuple[list[Stop], int]:
    # 下标指向第一个可以按需顺延的后续活动，显式指定的时间不允许悄悄改变。
    rows = list(base)
    shapes = {"add": {"add"}, "remove": set(), "reschedule": {"start"},
              "resize": {"duration_s"}, "shift_after": {"delta_s"}}
    given = {k for k in ("add", "start", "duration_s", "delta_s") if getattr(op, k) is not None}
    if op.kind not in shapes or shapes[op.kind] != given:
        raise ValueError("WRONG_ARGUMENTS")
    if op.kind == "add" and op.target == "":
        pos = -1
    else:
        pos = next((i for i, s in enumerate(rows) if s.id == op.target), -1)
        if pos < 0:
            raise ValueError("TARGET_NOT_FOUND")
    if op.kind == "add":
        if not isinstance(op.add, Stop):
            raise ValueError("BAD_STOP")
        rows.insert(pos + 1, op.add)
        return rows, pos + 2
    s = rows[pos]
    if s.fixed:
        raise ValueError("FIXED_ACTIVITY")
    if op.kind == "remove":
        rows.pop(pos)
        return rows, pos
    if op.kind == "reschedule":
        if type(op.start) is not int:
            raise ValueError("INVALID_CLOCK")
        rows[pos] = replace(s, start=op.start, end=op.start + s.end - s.start)
    elif op.kind == "resize":
        if type(op.duration_s) is not int or op.duration_s <= 0 or s.kind == "milestone":
            raise ValueError("INVALID_DURATION")
        rows[pos] = replace(s, end=s.start + op.duration_s)
    elif op.kind == "shift_after":
        if type(op.delta_s) is not int or not op.delta_s:
            raise ValueError("INVALID_SHIFT")
        # 明确的整段平移，包含目标活动，至下一固定项之前。上层应把范围展示给用户。
        for i in range(pos, len(rows)):
            x = rows[i]
            if x.fixed:
                break
            rows[i] = replace(x, start=x.start + op.delta_s, end=x.end + op.delta_s)
        return rows, len(rows)
    return rows, pos + 1


def _forward(rows: list[Stop], first: int, legs: Legs, now: int) -> None:
    """仅修复从改动点向后传播的延迟。有空档则吸收，保持原顺序、原时长。"""
    if first < 1:
        return
    for i in range(first, len(rows)):
        a, b = rows[i - 1], rows[i]
        if b.fixed:
            return
        journey = _travel(a, b, legs, now)
        if journey is None or b.buffer_s is None:
            return
        earliest = a.end + journey + b.buffer_s
        if earliest <= b.start:
            return
        after = (earliest + 59) // 60 * 60
        rows[i] = replace(b, start=after, end=after + b.end - b.start)
        if rows[i].end > DAY or after >= DAY:
            return


def assess(base: tuple[Stop, ...], legs: Legs, now: int,
           change: Change | None = None, *, policy: str = "strict") -> Result:
    """无变更时只查原行程。有变更时形成只读模拟。输入错误抛出 ValueError。"""
    if type(now) is not int or policy not in {"strict", "reflow"}:
        raise ValueError("BAD_POLICY_OR_CLOCK")
    if policy == "reflow" and (change is None or change.kind == "shift_after"):
        raise ValueError("INCOMPATIBLE_POLICY")
    _validate(base)
    rows, first = _apply(base, change) if change else (list(base), len(base))
    _validate(tuple(rows))
    if policy == "reflow":
        _forward(rows, first, legs, now)
    proposed = tuple(rows)
    problems = _scan(proposed, legs, now)
    old = {s.id: s for s in base}
    new = {s.id: s for s in proposed}
    if any(s.fixed and new.get(s.id) != s for s in base):
        raise ValueError("FIXED_ACTIVITY")
    delta = []
    for key in dict.fromkeys((*new, *old)):
        a, b = old.get(key), new.get(key)
        if a == b:
            continue
        reason = "add" if not a else "remove" if not b else "direct"
        if a and b and change and change.kind == "shift_after":
            reason = "shift_after"
        elif a and b and change and key != change.target:
            reason = "reflow"
        delta.append(Delta(key, (a.start, a.end) if a else None, (b.start, b.end) if b else None, reason))
    if change and not delta:
        raise ValueError("NO_CHANGE")
    state = "timing_ok"
    if problems:
        state = "unverified" if all(e.code in {"ROUTE_UNKNOWN", "BUFFER_UNKNOWN"} for e in problems) else "blocked"
    return Result(state, proposed, problems, tuple(delta))
