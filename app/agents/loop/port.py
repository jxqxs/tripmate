"""R7 只读业务端口。复用现有计划、窗口校验和来源读回，不创建提案、不授权、不成书。"""
from __future__ import annotations

import hashlib
import json
import re
import uuid

from sqlalchemy import text

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.journal.book import latest_book_id
from app.journal.intent import ASK_HELP, parse_intent
from app.journal.service import read_journal
from app.memory.preferences import (
    list_preferences,
    normalize_value,
    parse_minutes,
    retrieve_preferences,
    revoke_preference,
    save_preference,
)
from app.rules.travel import WindowRequest, check_visit_window, evaluate_return_window
from app.services.plan_time import activity_span, clock_minutes, format_clock
from app.services.plans import read_plan
from app.services.route_recommend import plan_route, read_candidates
from app.services.trips import TripError, bind_user, read_trip

HOLD = re.compile(r"(别改|先别改|不要改|不用改|不改了|不挪了|不调整了|不用了|算了|先这样|只是问问|她说要改|他说要改|朋友说要改|听说要改|转告)")
EXPLORE = re.compile(r"(比如|譬如|比方说|举个例子|打个比方|假如|要是|如果|只是举例)")
CONSULT = re.compile(r"(怎么改|先讲一下|怎么样|行不行|可以吗|好不好|能不能|会不会|是否|问问|咨询)")
HOLD_JOURNAL_LOOP = re.compile(
    r"((手账|第[一二三四五六七八九十\d]+页|这段).{0,10}(别动|先别动|不要动|先不要动|别改|先别改|不要改|先不要改))"
    r"|((只改行程|先别动|先不要动|不要动|先别改|先不要改).{0,8}(手账|页|段))"
    r"|只改行程"
)
VAGUE = re.compile(r"刚才那条")
ASK_ONLY = re.compile(r"(只用目前能用的素材|只使用目前能用的素材|只用现有素材)")
TIME = re.compile(r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?!\d)")
SAVE_MARK = re.compile(r"(帮我记住|记住|记一下|记下|保存|记下来|收录)")
FORGET_MARK = re.compile(r"(忘掉|忘记|删掉|删除|移除|撤回|别记|不要记|不要保留|去掉|清除)")
INTEREST_CUE = re.compile(r"(喜欢|兴趣|爱拍|想拍|拍|红砖|建筑|偏好)")
WALK_CUE = re.compile(r"(走路|步行|步数|最多走|两段路|路加起来|分钟)")
PRESERVE_MARK = re.compile(r"(保留|留着|仍要|还是要|留下)")


def _problem(code: str, message: str) -> dict:
    return {"code": code, "message": message}


def _trip_zone(runtime):
    name = str(getattr(runtime, "timezone", "") or "Asia/Shanghai")
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("Asia/Shanghai")


def _parse_clock(value: str) -> tuple[int, int, int] | None:
    parts = str(value or "").strip().split(":")
    if len(parts) not in {2, 3}:
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    return hour, minute, second


def _clock_text(total_seconds: int) -> str:
    total_seconds = int(total_seconds)
    hours = (total_seconds // 3600) % 24
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}" if seconds else f"{hours:02d}:{minutes:02d}"


def _span_text(seconds: int) -> str:
    seconds = int(seconds)
    if seconds % 60 == 0:
        return f"{seconds // 60} 分钟"
    minutes, rest = divmod(seconds, 60)
    if minutes == 0:
        return f"{rest} 秒"
    return f"{minutes} 分 {rest} 秒"


def _clock_dt(runtime, plan: dict, activity: dict, clock: str):
    parsed = _parse_clock(clock)
    if parsed is None:
        return None
    zone = _trip_zone(runtime)
    day = int(activity.get("day") or 1)
    dates = plan.get("dates") or []
    zone = _trip_zone(runtime)
    if 1 <= day <= len(dates):
        try:
            base = datetime.strptime(str(dates[day - 1]), "%Y-%m-%d").date()
        except ValueError:
            return None
    elif dates:
        try:
            base = datetime.strptime(str(dates[0]), "%Y-%m-%d").date() + timedelta(days=day - 1)
        except ValueError:
            return None
    else:
        clock_now = getattr(runtime, "clock", None)
        moment = clock_now() if callable(clock_now) else datetime.now(zone)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=zone)
        base = moment.astimezone(zone).date() + timedelta(days=day - 1)
    hour, minute, second = parsed
    return datetime(base.year, base.month, base.day, hour, minute, second, tzinfo=zone)


def source_token(version: str, note: str, allowed: bool, exists: bool = True) -> str:
    """来源版本令牌：同时绑定已授权版本、授权状态和正文摘要。"""
    if not exists:
        return "missing"
    digest = hashlib.sha256((note or "").encode("utf-8")).hexdigest()[:16] if note else "empty"
    return f"{version}:{1 if allowed else 0}:{digest}"


class ProjectPort:
    """会话内别名绑定真实编号。模型只看见别名和安全标签。"""

    def __init__(self, runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, thread_id: str):
        self.runtime = runtime
        self.owner_id = owner_id
        self.trip_id = trip_id
        self.thread_id = str(thread_id)
        self.activity_alias: dict[str, str] = {}
        self.source_alias: dict[str, str] = {}
        self.plan_revision: int | None = None
        self.source_revision: int | None = None
        self.source_print = ""
        self.source_versions: dict[str, str] = {}

    def _scope_ok(self, scope) -> None:
        if str(scope.user) != str(self.owner_id) or str(scope.trip) != str(self.trip_id) or str(scope.thread) != self.thread_id:
            raise PermissionError("SESSION_SCOPE")
        if read_trip(self.runtime.engine, self.owner_id, self.runtime.environment, self.trip_id) is None:
            raise PermissionError("NOT_FOUND")

    def _alias(self, table: dict[str, str], real: str, prefix: str) -> str:
        for alias, value in table.items():
            if value == real:
                return alias
        alias = f"{prefix}{len(table) + 1}"
        table[alias] = real
        return alias

    def stable_activity_id(self, alias: str) -> str:
        """Resolve the current model-visible alias to the server-owned stable ID."""
        return str(self.activity_alias.get(str(alias)) or "")

    def itinerary(self, scope) -> dict:
        self._scope_ok(scope)
        current = read_plan(self.runtime.engine, self.owner_id, self.runtime.environment, self.trip_id)
        if current is None:
            raise TripError(404, "NOT_FOUND")
        self.plan_revision = int(current["revision"])
        activities = []
        locked = None
        for item in current["plan"].get("activities") or []:
            if item.get("status") == "cancelled":
                continue
            real = str(item.get("id") or "")
            activities.append(
                {
                    "id": self._alias(self.activity_alias, real, "a"),
                    "name": str(item.get("name") or "未命名活动"),
                    "start": str(item.get("start") or ""),
                    "end": str(item.get("end") or item.get("start") or ""),
                    "locked": bool(item.get("locked")),
                }
            )
            if item.get("locked"):
                locked = item
        travel = int((locked or {}).get("travel_min") or 0)
        buffer = int((locked or {}).get("buffer_min") or 0)
        return {
            "revision": self.plan_revision,
            "activities": activities,
            "constraints": {"transfer_min": travel, "buffer_min": buffer},
        }

    def _source_rows(self) -> list[dict]:
        rows = []
        with self.runtime.engine.begin() as conn:
            bind_user(conn, self.owner_id, self.runtime.environment)
            for row in conn.execute(
                text(
                    """
                    SELECT public_id, place, omitted, version
                    FROM app.journal_moments
                    WHERE trip_id = :trip
                    ORDER BY seq
                    """
                ),
                {"trip": self.trip_id},
            ).mappings():
                if row["omitted"]:
                    continue
                label = str(row["place"] or "").strip() or "已授权原话"
                version = str(int(row["version"] or 1))
                self.source_versions[str(row["public_id"])] = version
                rows.append({"real": str(row["public_id"]), "label": label, "allowed": True, "version": version})
            for row in conn.execute(
                text(
                    """
                    SELECT q.id, q.payload,
                           EXISTS (
                             SELECT 1 FROM app.quest_materials m
                             WHERE m.quest_id = q.id AND m.revoked_at IS NULL AND m.allowed_for_journal
                           ) AS allowed,
                           COALESCE((
                             SELECT MAX(jm.version) FROM app.journal_moments jm
                             WHERE jm.trip_id = q.trip_id AND jm.source_ref = CAST(q.id AS text) AND jm.omitted = false
                           ), 0) AS version,
                           COALESCE((
                             SELECT m.body FROM app.quest_materials m
                             WHERE m.quest_id = q.id AND m.revoked_at IS NULL
                             ORDER BY m.created_at DESC LIMIT 1
                           ), '') AS note
                    FROM app.quests q
                    WHERE q.trip_id = :trip AND q.state = 'done'
                    """
                ),
                {"trip": self.trip_id},
            ).mappings():
                payload = row["payload"] if isinstance(row["payload"], dict) else {}
                if isinstance(row["payload"], str):
                    try:
                        payload = json.loads(row["payload"])
                    except json.JSONDecodeError:
                        payload = {}
                label = str(payload.get("loop_label") or "").strip()
                if not label:
                    # 未授权正文不外发。没有安全别名时只给占位标签。
                    label = "已授权记录" if row["allowed"] else "未授权记录"
                version = source_token(str(int(row["version"] or 0)), str(row["note"] or ""), bool(row["allowed"]))
                self.source_versions[str(row["id"])] = version
                rows.append({"real": str(row["id"]), "label": label, "allowed": bool(row["allowed"]), "version": version})
        return rows

    def sources(self, scope) -> dict:
        self._scope_ok(scope)
        rows = self._source_rows()
        journal_id = latest_book_id(self.runtime, self.owner_id, self.trip_id)
        revision = 1
        if journal_id is not None:
            revision = int(read_journal(self.runtime, self.owner_id, journal_id).get("revision") or 1)
        self.source_revision = revision
        self.source_print = json.dumps([(item["real"], item["allowed"], item["label"], item["version"]) for item in rows], ensure_ascii=False)
        return {
            "revision": revision,
            "sources": [
                {"id": self._alias(self.source_alias, item["real"], "s"), "label": item["label"], "allowed": item["allowed"]}
                for item in rows
            ],
        }

    def _blocked(self, text: str) -> dict | None:
        if HOLD.search(text) or ASK_HELP.search(text) or EXPLORE.search(text) or CONSULT.search(text):
            return _problem("NOT_APPROVED", "这句还不能当成要改的请求，没有生成提案。")
        intent = parse_intent(text)
        if getattr(intent, "route", "") in {"undo_patch", "decide"}:
            return _problem("NOT_APPROVED", "确认、重做或撤销不会记成旅行安排。")
        return None

    def move_evidence(self, scope, text: str, focus: dict, proposal: dict) -> dict:
        """Server-side evidence for a missing-read preview_move, derived from this turn only."""
        self._scope_ok(scope)
        if self._blocked(text):
            return {"wants_move": False, "unambiguous": True, "clock": None, "stable_id": ""}
        times = [
            f"{int(h):02d}:{m}" + (f":{sec}" if sec else "")
            for h, m, sec in re.findall(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?(?!\d)", text or "")
        ]
        if not times:
            return {"wants_move": True, "unambiguous": True, "clock": None, "stable_id": ""}
        if len(times) != 1:
            return {"wants_move": True, "unambiguous": False, "clock": None, "stable_id": ""}
        target = str(focus.get("target") or "")
        mapped = self.activity_alias.get(target, "") if target else ""
        stable = str(focus.get("stable") or "")
        if stable and mapped and mapped != stable:
            return {"wants_move": True, "unambiguous": True, "clock": times[0], "stable_id": mapped}
        return {"wants_move": True, "unambiguous": True, "clock": times[0], "stable_id": stable or mapped}

    def move(self, scope, text: str, focus: dict, revision: int, target: str, start: str) -> dict:
        self._scope_ok(scope)
        blocked = self._blocked(text)
        if blocked:
            return blocked
        current = read_plan(self.runtime.engine, self.owner_id, self.runtime.environment, self.trip_id)
        if current is None or int(current["revision"]) != int(revision) or self.plan_revision != int(revision):
            return _problem("STALE", "行程已变化，请先刷新。")
        real = self.activity_alias.get(target)
        activities = [item for item in current["plan"].get("activities") or [] if item.get("status") != "cancelled"]
        act = next((item for item in activities if str(item.get("id") or "") == real), None)
        if act is None:
            return _problem("AMBIGUOUS", "你指的是哪一站？")
        if act.get("locked"):
            return _problem("LOCKED", "这项已锁定，行程未变。")
        named = [item for item in activities if not item.get("locked") and str(item.get("name") or "") and str(item.get("name")) in text]
        focus_real = self.activity_alias.get(str(focus.get("target") or ""))
        same_name = [item for item in activities if not item.get("locked") and str(item.get("name") or "") == str(act.get("name") or "")]
        if VAGUE.search(text) and not named:
            return _problem("AMBIGUOUS", "你指的是哪一站？")
        if named:
            if len(named) != 1 or str(named[0].get("id")) != real:
                return _problem("AMBIGUOUS", "你指的是哪一站？")
        elif focus_real != real or len(same_name) != 1:
            return _problem("AMBIGUOUS", "你指的是哪一站？")
        elif (focus.get("slot") != "time" or focus.get("stable") != real
              or type(focus.get("revision")) is not int or focus["revision"] != revision):
            # Same continuation guard for explicit itinerary reads and prerequisite reads.
            return _problem("STALE", "行程已变化，请重新说明要改哪一站和几点。")
        normalized_start = _parse_clock(start)
        if normalized_start is None:
            return _problem("MISSING_TIME", "想改到具体几点？")
        start_clock = f"{normalized_start[0]:02d}:{normalized_start[1]:02d}" + (f":{normalized_start[2]:02d}" if normalized_start[2] else "")
        spoken_times = [
            f"{int(h):02d}:{m}" + (f":{sec}" if sec else "")
            for h, m, sec in re.findall(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?(?!\d)", text)
        ]
        if spoken_times != [start_clock]:
            return _problem("MISSING_TIME", "想改到具体几点？")
        _start, _end, duration_min = activity_span(act)
        activity_seconds = duration_min * 60
        locked = next((item for item in activities if item.get("locked") and int(item.get("day") or 1) == int(act.get("day") or 1)), None)
        if locked is None:
            locked = next((item for item in activities if item.get("locked") and int(item.get("day") or 1) > int(act.get("day") or 1)), None)
        plan_payload = current["plan"]
        start_at = _clock_dt(self.runtime, plan_payload, act, start_clock)
        if start_at is None:
            return _problem("UNKNOWN", "出发时间无法核实，没有生成提案。")
        end_clock = format_clock(clock_minutes(start_clock) + duration_min)
        if locked is not None:
            return_at = _clock_dt(self.runtime, plan_payload, locked, str(locked.get("start") or ""))
            travel_raw = locked.get("travel_min")
            buffer_raw = locked.get("buffer_min")
            transfer_seconds = None if travel_raw is None or type(travel_raw) is not int else int(travel_raw) * 60
            buffer_seconds = None if buffer_raw is None or type(buffer_raw) is not int else int(buffer_raw) * 60
            window = evaluate_return_window(
                start_at=start_at,
                activity_seconds=activity_seconds,
                transfer_seconds=transfer_seconds,
                return_at=return_at,
                buffer_seconds=buffer_seconds,
            )
            if window["status"] == "unknown" or return_at is None:
                return {
                    "code": "UNKNOWN",
                    "message": "这段路或返程时间无法核实，没有生成提案。",
                    "window": {"status": "unknown"},
                }
            arrival = window["arrival_at"]
            arrival_clock = arrival.strftime("%H:%M:%S") if arrival.second else arrival.strftime("%H:%M")
            latest_clock = window["latest_start"].strftime("%H:%M")
            remaining_text = _span_text(max(0, window["remaining_seconds"])) if window["remaining_seconds"] >= 0 else _span_text(-window["remaining_seconds"])
            buffer_text = _span_text(window["buffer_seconds"])
            return_clock = return_at.strftime("%H:%M:%S") if return_at.second else return_at.strftime("%H:%M")
            if window["status"] == "late":
                message = (
                    f"这样预计会晚于返程时刻 {_span_text(window['late_seconds'])}，{arrival_clock} 到站，"
                    f"返程是 {return_clock}。最晚 {latest_clock} 出发，你想改到几点？"
                )
                return {
                    "code": "CONFLICT",
                    "latest_start": latest_clock,
                    "message": message,
                    "window": {
                        "status": "late",
                        "arrival": arrival.isoformat(),
                        "remaining_seconds": window["remaining_seconds"],
                        "buffer_seconds": window["buffer_seconds"],
                        "slack_seconds": window["slack_seconds"],
                        "latest_start": window["latest_start"].isoformat(),
                        "late_seconds": window["late_seconds"],
                    },
                }
            if window["status"] == "buffer_short":
                short = window["short_seconds"]
                tail = f"，还差 {_span_text(short)}"
                message = (
                    f"这样 {arrival_clock} 到站，只剩 {remaining_text}。要留够 {buffer_text}{tail}，"
                    f"最晚 {latest_clock} 出发。你想改到几点？"
                )
                return {
                    "code": "CONFLICT",
                    "latest_start": latest_clock,
                    "message": message,
                    "window": {
                        "status": "buffer_short",
                        "arrival": arrival.isoformat(),
                        "remaining_seconds": window["remaining_seconds"],
                        "buffer_seconds": window["buffer_seconds"],
                        "slack_seconds": window["slack_seconds"],
                        "latest_start": window["latest_start"].isoformat(),
                        "short_seconds": short,
                    },
                }
            preview_summary = f"这样 {arrival_clock} 到站，还余 {remaining_text}，扣除 {buffer_text}缓冲另余 {_span_text(window['slack_seconds'])}。"
            return {
                "code": "PREVIEW",
                "message": preview_summary,
                "window": {
                    "status": "fits",
                    "arrival": arrival.isoformat(),
                    "remaining_seconds": window["remaining_seconds"],
                    "buffer_seconds": window["buffer_seconds"],
                    "slack_seconds": window["slack_seconds"],
                    "latest_start": window["latest_start"].isoformat(),
                },
                "card": {
                    "domain": "plan",
                    "needs_confirm": True,
                    "revision": revision,
                    "target": target,
                    "start": start_clock[:5],
                    "end": end_clock,
                    "summary": f"{act.get('name')}可改为 {start_clock[:5]}–{end_clock}，待确认。",
                },
            }
        return {
            "code": "PREVIEW",
            "card": {
                "domain": "plan",
                "needs_confirm": True,
                "revision": revision,
                "target": target,
                "start": start_clock[:5],
                "end": end_clock,
                "summary": f"{act.get('name')}可改为 {start_clock[:5]}–{end_clock}，待确认。",
            },
        }

    def book(self, scope, text: str, revision: int, include: list[str]) -> dict:
        self._scope_ok(scope)
        blocked = self._blocked(text)
        if blocked:
            return blocked
        if HOLD_JOURNAL_LOOP.search(text or ""):
            return _problem("NOT_APPROVED", "这句要求手账先不动，没有生成手账提案。")
        rows = self._source_rows()
        current_print = json.dumps([(item["real"], item["allowed"], item["label"], item["version"]) for item in rows], ensure_ascii=False)
        if self.source_revision != int(revision) or current_print != self.source_print:
            return _problem("STALE", "可用素材已变化，请刷新。")
        by_alias = {alias: next(item for item in rows if item["real"] == real) for alias, real in self.source_alias.items()}
        if ASK_ONLY.search(text) and include:
            return _problem("NOT_APPROVED", "这句只要现有素材，没有加入新来源。")
        if not include:
            unnamed = [item for item in rows if (not item["allowed"]) and item["label"] and item["label"] in text and item["label"] not in {"未授权记录", "已授权记录"}]
            if unnamed and not ASK_ONLY.search(text):
                return _problem("MISSING_SOURCE", "请确认是否要将尚未授权的这条小记加入手账。")
        names = []
        chosen_labels = []
        for alias in include:
            item = by_alias.get(alias)
            if item is None:
                return _problem("NOT_APPROVED", "未能确认新加入的来源。")
            same = [row for row in rows if row["label"] == item["label"]]
            if item["allowed"] or item["label"] in {"未授权记录", "已授权记录"} or item["label"] not in text or len(same) != 1:
                return _problem("NOT_APPROVED", "未能确认新加入的来源。")
            names.append(item["label"])
            chosen_labels.append(item["label"])
        if len(set(chosen_labels)) != len(chosen_labels):
            return _problem("AMBIGUOUS", "同名记录不止一条，请再说具体是哪一条。")
        ops = [{"op": "journal.include", "source": alias} for alias in include] + [{"op": "journal.build", "scope": "current_trip"}]
        note = "拟加入“" + "、".join(names) + "”，再" if names else "拟仅用已授权来源"
        return {
            "code": "PREVIEW",
            "card": {
                "domain": "journal",
                "revision": revision,
                "needs_confirm": True,
                "ops": ops,
                "summary": note + "重排手账，待确认。",
            },
        }

    # ---- R9 preference and route consultation tools (read-only except explicit preference writes) ----
    def preferences(self, scope) -> dict:
        self._scope_ok(scope)
        bundle = retrieve_preferences(self.runtime, self.owner_id, self.trip_id, purpose="route_recommendation")
        items = [item for item in bundle.get("items") or [] if item.get("allow_model")]
        allowed = {item["ref"] for item in items}
        retrieval = dict(bundle.get("retrieval") or {})
        retrieval["refs"] = [ref for ref in retrieval.get("refs") or [] if ref in allowed]
        retrieval["versions"] = {k: v for k, v in (retrieval.get("versions") or {}).items() if k in allowed}
        return {"items": items, "retrieval": retrieval}

    def places(self, scope) -> dict:
        self._scope_ok(scope)
        rows = read_candidates(self.runtime, self.owner_id, self.trip_id)
        return {"places": rows}

    def save_preference(self, scope, text: str, key: str, value: str, target_scope: str = "trip", purpose: str = "route_recommendation") -> dict:
        self._scope_ok(scope)
        if not SAVE_MARK.search(text) or FORGET_MARK.search(text):
            return _problem("NOT_APPROVED", "这句没有明确的保存偏好请求，没有写入。")
        if purpose != "route_recommendation":
            return _problem("NOT_APPROVED", "偏好用途不匹配，没有跨用途写入。")
        try:
            normalized = normalize_value(key, value)
        except TripError:
            return _problem("NOT_APPROVED", "偏好值无法识别，没有写入。")
        if key == "walk_max_min":
            minutes = parse_minutes(normalized)
            tokens = re.findall(r"(\d{1,4}|[零一二两三四五六七八九十]{1,3})\s*(?:分钟|分)", text)
            parsed = [parse_minutes(token) for token in tokens]
            if not WALK_CUE.search(text) or minutes not in parsed:
                return _problem("NOT_APPROVED", "你说的步行限制和保存值对不上，没有写入。")
        else:
            stripped = normalized.strip()
            if stripped not in text or not INTEREST_CUE.search(text):
                return _problem("NOT_APPROVED", "你说的兴趣和保存值对不上，没有写入。")
        wants_long = target_scope == "long_term" or bool(re.search(r"(长期|永久|以后都|一直记)", text))
        allow_long = bool(getattr(self.runtime, "allow_long_term", False))
        use_scope = "long_term" if wants_long and allow_long else "trip"
        try:
            item = save_preference(
                self.runtime,
                self.owner_id,
                self.trip_id,
                key,
                normalized,
                purpose=purpose,
                allow_model=True,
                scope=use_scope,
                allow_long_term=allow_long,
            )
        except TripError as exc:
            return _problem(exc.code if exc.code == "SOURCE_REVOKED" else "NOT_APPROVED", "这条偏好没有写入。")
        if key == "walk_max_min":
            label = f"两段步行最多 {item['value']} 分钟"
        else:
            label = f"兴趣偏好“{item['value']}”"
        note = "（当前没有长期记忆授权，只保存在本次旅行）" if use_scope == "trip" and wants_long else ""
        note = note if use_scope == "trip" and wants_long else ""
        if use_scope == "trip" and "本次旅行" not in label:
            message = f"已记到本次旅行：{label}{note}。"
        else:
            message = f"已保存：{label}。"
        return {"code": "OK", "preference": item, "message": message}

    def forget_preference(self, scope, text: str, key: str) -> dict:
        self._scope_ok(scope)
        if not FORGET_MARK.search(text):
            return _problem("NOT_APPROVED", "这句没有明确的忘记偏好请求，没有撤回。")
        preserves = set()
        for match in PRESERVE_MARK.finditer(text):
            tail = text[match.end(): match.end() + 14]
            if WALK_CUE.search(tail):
                preserves.add("walk_max_min")
            if INTEREST_CUE.search(tail) and not WALK_CUE.search(tail):
                preserves.add("interest")
        if key in preserves:
            return _problem("NOT_APPROVED", "这句要求保留这项偏好，没有撤回。")
        active = list_preferences(self.runtime, self.owner_id, self.trip_id, purpose="route_recommendation").get("items") or []
        current = next((item for item in active if item["key"] == key), None)
        if current is None:
            return _problem("NOT_FOUND", "这条偏好当前不存在，未改动。")
        if key == "interest":
            values = [current["value"], current["value"][:2]]
            if not (INTEREST_CUE.search(text) or any(token and token in text for token in values)):
                return _problem("NOT_APPROVED", "你没有明确指认要忘掉的兴趣偏好，未撤回。")
        else:
            if not WALK_CUE.search(text):
                return _problem("NOT_APPROVED", "你没有明确指认要忘掉的步行限制，未撤回。")
            preserve_match = re.search(r"保留.{0,8}步行", text)
            if preserve_match and re.search(r"忘掉.{0,20}步行", text):
                return _problem("NOT_APPROVED", "这句要求保留步行限制，没有撤回。")
        try:
            revoke_preference(self.runtime, self.owner_id, self.trip_id, key, scope="trip")
        except TripError:
            return _problem("NOT_FOUND", "这条偏好当前不存在，未改动。")
        remaining = [
            item
            for item in list_preferences(self.runtime, self.owner_id, self.trip_id, purpose="route_recommendation").get("items") or []
            if item["key"] != key
        ]
        safe_remaining = [
            {k: item.get(k) for k in ("ref", "key", "value", "version", "scope", "purpose")}
            for item in remaining
        ]
        if remaining:
            kept = "；".join(
                f"两段步行最多 {item['value']} 分钟" if item["key"] == "walk_max_min" else f"兴趣偏好“{item['value']}”"
                for item in remaining
            )
            label = "兴趣偏好" if key == "interest" else "步行限制"
            message = f"已忘掉{label}；保留了：{kept}。"
        else:
            message = "已忘掉这条偏好；当前旅行没有其他路线偏好了。"
        return {"code": "OK", "remaining": safe_remaining, "message": message}

    def recommend(self, scope, start: str, current_walk_max_min=None, current_interest=None) -> dict:
        self._scope_ok(scope)
        plan = read_plan(self.runtime.engine, self.owner_id, self.runtime.environment, self.trip_id)
        if plan is None:
            return {"status": "need_route", "message": "还没有行程，无法确定锁定返程。", "choices": [], "skipped": []}
        activities = [item for item in plan["plan"].get("activities") or [] if item.get("status") != "cancelled"]
        locked = next((item for item in activities if item.get("locked")), None)
        if locked is None or not locked.get("start"):
            return {"status": "need_route", "message": "行程里没有锁定返程，无法核实来得及去哪儿。", "choices": [], "skipped": []}
        now = self.runtime.clock() if getattr(self.runtime, "clock", None) is not None else datetime.now(ZoneInfo("Asia/Shanghai"))
        if now.tzinfo is None:
            now = now.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        lock_h, lock_m = str(locked["start"]).split(":")[:2]
        locked_at = now.replace(hour=int(lock_h), minute=int(lock_m), second=0, microsecond=0)
        if start:
            hour, minute = str(start).split(":")
            start_at = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
            if start_at < now:
                start_at = now
        else:
            start_at = now
        if locked_at <= start_at:
            locked_at = locked_at + timedelta(days=1)
        buffer_min = int(locked.get("buffer_min") or 0)
        result = plan_route(
            self.runtime,
            self.owner_id,
            self.trip_id,
            start=start_at,
            locked_at=locked_at,
            buffer_min=buffer_min,
            as_of=now,
            current_walk_max_min=current_walk_max_min,
            current_interest=current_interest,
            purpose="route_recommendation",
        )
        result["as_of"] = now.isoformat()
        result["start"] = start_at.isoformat()
        result["plan_revision"] = int(plan["revision"])
        return result
