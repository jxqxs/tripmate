"""R13 统一上下文管理与多任务工作记忆。

ContextManager 提供跨模块读取旅行事实的唯一入口：
- 正式行程阶段按 trip_id 读取 app.plan_versions 与 PostgreSQL 业务事实；
- 草案阶段没有 trip_id 时按 thread_id 读取 pending_drafts 中的草案事实；
- 多任务工作记忆按 environment、owner_id、thread_id 和旅行/草案范围隔离，
  以每个任务独立的版本号做乐观并发控制，旧快照不会覆盖新状态。
"""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Callable

from sqlalchemy import text

from app.services.cache import redis_ready
from app.services.pending_cards import read_pending
from app.services.trip_drafts import read_pending_draft
from app.services.trips import bind_user

WORKING_TTL = 86400  # 工作记忆默认 24 小时
HISTORY_DEFAULT = 12  # 默认最近 12 条消息（约 6 轮完整对话）
HISTORY_EXPANDED = 20  # 上下文需要时动态扩展到 20 条
_LOCAL_GATE = RLock()
_STALE = object()
_MISSING = object()

_EXPAND_RE = re.compile(r"(刚才|刚刚|之前|前面|上次|上一个|那个|这家|那家|第二|第三|第一|还有|还是|换一批|继续)")
SUMMARY_TRIGGER_TURNS = 10  # 超过 10 轮用户消息才生成结构化摘要
SUMMARY_STEP_TURNS = 5  # 之后每增加 5 轮更新一次
SUMMARY_RAW_MESSAGES = 12  # 结构化摘要之外始终保留最近 12 条原始消息


def _now_dt(runtime) -> datetime:
    """作用：取当前业务时刻，优先使用可替换时钟。
    输入：runtime。
    输出：带时区的 datetime。
    """
    clock = getattr(runtime, "clock", None)
    now = clock() if callable(clock) else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now


def _now_iso(runtime) -> str:
    return _now_dt(runtime).isoformat()


def _now_epoch(runtime) -> float:
    return _now_dt(runtime).timestamp()


def history_limit_for(spoken: str = "", expand: bool | None = None, base: int = HISTORY_DEFAULT) -> int:
    """作用：按当前话语决定模型读取的历史窗口大小（12 或 20 条）。
    输入：spoken 为用户原话；expand 可显式指定；base 为基础条数。
    输出：消息条数，最大 20。
    """
    if expand is None:
        expand = bool(_EXPAND_RE.search(spoken or ""))
    return min(HISTORY_EXPANDED, max(1, HISTORY_EXPANDED if expand else base))


def _decode(raw) -> dict:
    if not raw:
        return {"active_task": None, "tasks": {}, "pending_actions": {}, "version": 0}
    try:
        data = json.loads(raw) if isinstance(raw, (str, bytes)) else dict(raw)
    except Exception:
        return {"active_task": None, "tasks": {}, "pending_actions": {}, "version": 0}
    if not isinstance(data, dict):
        return {"active_task": None, "tasks": {}, "pending_actions": {}, "version": 0}
    if not isinstance(data.get("tasks"), dict):
        data["tasks"] = {}
    if not isinstance(data.get("pending_actions"), dict):
        data["pending_actions"] = {}
    data.setdefault("active_task", None)
    data.setdefault("version", 0)
    return data


def _encode(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)


def _working_key(runtime, owner_id, thread_id, scope: str) -> str:
    return f"wm:{runtime.environment}:{owner_id}:{thread_id or 'none'}:{scope}"


def _expire_tasks(doc: dict, now_epoch: float) -> bool:
    changed = False
    tasks = doc.get("tasks") or {}
    for name in list(tasks.keys()):
        task = tasks.get(name)
        if not isinstance(task, dict):
            tasks.pop(name, None)
            changed = True
            continue
        expires = task.get("expires_at")
        try:
            if expires is not None and float(expires) <= now_epoch:
                tasks.pop(name, None)
                changed = True
        except (TypeError, ValueError):
            pass
    actions = doc.get("pending_actions") or {}
    for name in list(actions.keys()):
        action = actions.get(name)
        try:
            if isinstance(action, dict) and action.get("expires_at") is not None and float(action["expires_at"]) <= now_epoch:
                actions.pop(name, None)
                changed = True
        except (TypeError, ValueError):
            pass
    if doc.get("active_task") and doc["active_task"] not in tasks:
        doc["active_task"] = next(iter(tasks.keys()), None)
        changed = True
    return changed


def _mutate(runtime, owner_id, thread_id, scope: str, mutator: Callable[[dict], tuple[Any, bool, bool]]):
    """在 Redis WATCH 或本地锁下原子修改工作记忆。
    mutator(doc) 返回 (result, changed, save)；save 为 False 表示只读不改。
    """
    key = _working_key(runtime, owner_id, thread_id, scope)
    now_epoch = _now_epoch(runtime)
    if redis_ready(getattr(runtime, "redis", None)):
        from redis.exceptions import WatchError

        for _ in range(6):
            try:
                with runtime.redis.pipeline() as pipe:
                    pipe.watch(key)
                    doc = _decode(pipe.get(key))
                    expired = _expire_tasks(doc, now_epoch)
                    result, changed, save = mutator(doc)
                    if result is _STALE:
                        pipe.unwatch()
                        return None
                    if not changed and not expired:
                        pipe.unwatch()
                        return result
                    if not save and not expired:
                        pipe.unwatch()
                        return result
                    doc["version"] = int(doc.get("version") or 0) + 1
                    pipe.multi()
                    pipe.set(key, _encode(doc), ex=WORKING_TTL)
                    pipe.execute()
                    return result
            except WatchError:
                continue
        return None
    with _LOCAL_GATE:
        if getattr(runtime, "working_memory", None) is None:
            runtime.working_memory = {}
        store = runtime.working_memory
        doc = _decode(store.get(key))
        expired = _expire_tasks(doc, now_epoch)
        result, changed, save = mutator(doc)
        if result is _STALE:
            return None
        if (changed and save) or (expired and save):
            doc["version"] = int(doc.get("version") or 0) + 1
            store[key] = _encode(doc)
        return result


def _read_working(runtime, owner_id, thread_id, scope: str) -> dict:
    key = _working_key(runtime, owner_id, thread_id, scope)
    now_epoch = _now_epoch(runtime)
    if redis_ready(getattr(runtime, "redis", None)):
        doc = _decode(runtime.redis.get(key))
    else:
        with _LOCAL_GATE:
            doc = _decode((getattr(runtime, "working_memory", None) or {}).get(key))
    expired = _expire_tasks(doc, now_epoch)
    if expired and (doc.get("tasks") or doc.get("pending_actions") or doc.get("active_task")):
        # 过期清理写回，但不需要改变业务版本语义
        _mutate(runtime, owner_id, thread_id, scope, lambda current: (None, True, True))
    return doc


def _delete_working(runtime, owner_id, thread_id, scope: str) -> None:
    key = _working_key(runtime, owner_id, thread_id, scope)
    if redis_ready(getattr(runtime, "redis", None)):
        runtime.redis.delete(key)
    with _LOCAL_GATE:
        (getattr(runtime, "working_memory", None) or {}).pop(key, None)


def write_working_for_tests(runtime, owner_id, thread_id, scope: str, doc: dict) -> None:
    """测试辅助：直接写入一份工作记忆快照。"""
    key = _working_key(runtime, owner_id, thread_id, scope)
    raw = _encode(_decode(doc))
    if redis_ready(getattr(runtime, "redis", None)):
        runtime.redis.set(key, raw, ex=WORKING_TTL)
        return
    with _LOCAL_GATE:
        if getattr(runtime, "working_memory", None) is None:
            runtime.working_memory = {}
        runtime.working_memory[key] = raw


def ordered_candidates(task: dict | None) -> list[dict]:
    """作用：按实际展示顺序返回任务候选。
    输入：task 为任务状态字典。
    输出：候选列表（每项带 1-based index 与 candidate_id）。
    """
    if not isinstance(task, dict):
        return []
    candidates = [item for item in (task.get("candidates") or []) if isinstance(item, dict)]
    order = [str(item) for item in (task.get("display_order") or [])]
    by_id = {str(item.get("candidate_id") or ""): item for item in candidates}
    ordered: list[dict] = []
    seen: set[str] = set()
    for cid in order:
        item = by_id.get(cid)
        if item is not None and cid not in seen:
            ordered.append(item)
            seen.add(cid)
    for item in candidates:
        cid = str(item.get("candidate_id") or "")
        if cid and cid not in seen:
            ordered.append(item)
            seen.add(cid)
    out = []
    for index, item in enumerate(ordered, 1):
        row = dict(item)
        row["index"] = index
        out.append(row)
    return out


def resolve_candidate(
    task: dict | None,
    *,
    index: int | None = None,
    name: str | None = None,
    candidate_id: str | None = None,
) -> tuple[dict | None, str]:
    """作用：服务端根据工作记忆定位候选，不信任模型自造的对象 ID。
    输入：task、可选序号/名称/候选编号。
    输出：(候选, 错误码)。错误码为空表示成功。
    """
    items = ordered_candidates(task or {})
    if candidate_id:
        hit = next((item for item in items if str(item.get("candidate_id") or "") == str(candidate_id)), None)
        return (hit, "" if hit else "candidate_not_found")
    if index is not None:
        if 1 <= index <= len(items):
            return items[index - 1], ""
        return None, "index_out_of_range"
    if name:
        needle = re.sub(r"\s+", "", str(name)).lower()
        if needle:
            matches = []
            for item in items:
                hay = " ".join(
                    str(item.get(key) or "")
                    for key in ("name", "place", "train_no", "hotel_name", "hotelName", "address", "station", "from_station", "to_station")
                )
                if needle in re.sub(r"\s+", "", hay).lower():
                    matches.append(item)
            if len(matches) == 1:
                return matches[0], ""
            if len(matches) > 1:
                return None, "ambiguous"
            return None, "candidate_not_found"
    return None, "need_choice"


def find_candidate_in_text(task: dict | None, spoken: str) -> tuple[dict | None, str]:
    """作用：在用户话语里寻找任务候选的名称/车次，要求唯一命中。
    输入：task 与 spoken。
    输出：(候选, 错误码)。
    """
    text = re.sub(r"\s+", "", spoken or "").lower()
    items = ordered_candidates(task or {})
    matches: list[dict] = []
    for item in items:
        keys = []
        for field in ("name", "train_no", "hotel_name", "hotelName", "place", "address"):
            value = str(item.get(field) or "").strip()
            if len(value) >= 2:
                keys.append(re.sub(r"\s+", "", value).lower())
        if any(key and key in text for key in keys):
            matches.append(item)
    if len(matches) == 1:
        return matches[0], ""
    if len(matches) > 1:
        return None, "ambiguous"
    return None, "candidate_not_found"


_SUMMARY_PREF_RE = re.compile(
    r"(喜欢|偏好|想要|希望|爱吃|想吃|不喜欢|不太喜欢|不吃|忌口|预算|安静|靠窗|亲子|带娃|老人|轻松|别太累|文艺|博物馆|自然|拍照|早起|晚点起|购物|吃辣|清淡)"
)
_SUMMARY_EXCL_RE = re.compile(r"(不要|不想|不去|不吃|排除|别去|别选|避免|取消|算了|不用|不选|不考虑|不去哪)")
_SUMMARY_UNFIN_RE = re.compile(r"(还有|还没|待定|回头|稍后|等会|晚点|先不|下次|再聊|再问|没想好|不确定|再定|考虑|先这样|回头再说)")
_SUMMARY_TRIP_RE = re.compile(r"(去|到|玩|旅行|行程|安排|出发|返程|住|酒店|火车|高铁|景点|路线|预算|日期|天|玩几天|交通)")
_SUMMARY_CATEGORIES = ("background", "temporary_preferences", "unfinished", "exclusions")


def _load_json_payload(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            data = json.loads(value)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


def build_structured_payload(
    previous: dict | None,
    messages: list[dict],
    covered_seq: int,
    turn_count: int,
    source_id: str = "",
    reason: str = "turns>10",
) -> dict:
    """作用：把新增被覆盖消息增量整理成结构化摘要，保留每条来源序号。
    输入：previous 上一版摘要载荷；messages 已覆盖消息；covered_seq；turn_count；source_id；reason。
    输出：结构化 payload（背景、旅行临时偏好、未完成事项、排除项、原消息来源、事实引用）。
    """
    prev = previous if isinstance(previous, dict) else {}
    prev_covered = int(prev.get("covered_seq") or 0)
    out: dict[str, Any] = {key: list(prev.get(key) or []) for key in _SUMMARY_CATEGORIES}
    source_seqs = {int(x) for x in (prev.get("source_seqs") or []) if str(x).isdigit()}
    source_refs = [str(x) for x in (prev.get("source_refs") or []) if str(x).strip()]
    if source_id and str(source_id) not in source_refs:
        source_refs.append(str(source_id))

    def add(category: str, text: str, seq: int) -> None:
        clean = re.sub(r"\s+", " ", str(text or "")).strip()
        if not clean:
            return
        entries = out[category]
        if any(str(item.get("text") or "") == clean[:100] for item in entries if isinstance(item, dict)):
            return
        entries.append({"text": clean[:100], "seq": [int(seq)]})
        limit = 12 if category == "background" else 10
        if len(entries) > limit:
            out[category] = entries[-limit:]

    for row in messages or []:
        try:
            seq = int(row.get("seq"))
        except (TypeError, ValueError):
            continue
        if seq <= prev_covered or seq > int(covered_seq):
            continue
        if str(row.get("role") or "") != "user":
            continue
        source_seqs.add(seq)
        text = str(row.get("body") or "").strip()
        if not text:
            continue
        pref = bool(_SUMMARY_PREF_RE.search(text))
        excl = bool(_SUMMARY_EXCL_RE.search(text))
        unfin = bool(_SUMMARY_UNFIN_RE.search(text)) or bool(re.search(r"[?？]\s*$", text))
        if pref:
            add("temporary_preferences", text, seq)
        if excl:
            add("exclusions", text, seq)
        if unfin:
            add("unfinished", text, seq)
        if _SUMMARY_TRIP_RE.search(text) or not (pref or excl or unfin):
            # 没进入三类的普通用户消息按前两条背景保留，避免摘要变成空壳。
            if _SUMMARY_TRIP_RE.search(text) or len(out["background"]) < 2:
                add("background", text, seq)

    return {
        "kind": "structured",
        "covered_seq": int(covered_seq),
        "covered_from_seq": min(source_seqs) if source_seqs else int(prev.get("covered_from_seq") or 0),
        "turn_count": int(turn_count),
        "updated_reason": reason,
        "background": out["background"],
        "temporary_preferences": out["temporary_preferences"],
        "unfinished": out["unfinished"],
        "exclusions": out["exclusions"],
        "source_seqs": sorted(source_seqs),
        "source_refs": source_refs,
        "note": "摘要只作对话背景，不作为正式业务事实；已确认事实以当前行程/计划版本为准。",
    }


def _summary_budget_low(runtime, conn, environment: str, owner_id) -> bool:
    """作用：判断当天文本模型额度是否接近用尽，用于触发提前更新摘要。"""
    try:
        catalog = getattr(runtime, "catalog", None)
        limit = int(getattr(catalog, "daily_generation", 0) or 0)
        if limit <= 0:
            return False
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo as _Zone

        day = _dt.now(_Zone("Asia/Shanghai")).date()
        used = conn.execute(
            text("SELECT generation_used FROM app.daily_usage WHERE environment = :environment AND owner_id = :owner_id AND day = :day"),
            {"environment": environment, "owner_id": owner_id, "day": day},
        ).scalar()
        if used is None:
            return False
        return int(used) >= max(0, limit - 1)
    except Exception:
        return False


def maybe_update_summary(runtime, owner_id, thread_id, *, force: bool = False, reason: str = "") -> dict | None:
    """作用：按 R13 规则增量生成结构化摘要；失败时不推进 covered_seq。
    输入：runtime、owner_id、thread_id、force、reason。
    输出：新生成的摘要载荷；未触发或失败时为空。
    """
    if thread_id is None:
        return None
    try:
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            user_seqs = conn.execute(
                text(
                    """
                    SELECT seq FROM app.messages
                    WHERE environment = :environment AND thread_id = :thread_id AND role = 'user'
                    ORDER BY seq
                    """
                ),
                {"environment": runtime.environment, "thread_id": str(thread_id)},
            ).scalars().all()
            turns = len(user_seqs)
            if turns <= SUMMARY_TRIGGER_TURNS:
                return None
            latest = conn.execute(
                text(
                    """
                    SELECT rev, covered_seq, payload FROM app.summaries
                    WHERE environment = :environment AND thread_id = :thread_id AND kind = 'structured'
                    ORDER BY rev DESC LIMIT 1
                    """
                ),
                {"environment": runtime.environment, "thread_id": str(thread_id)},
            ).mappings().first()
            previous = _load_json_payload(latest.get("payload")) if latest is not None else {}
            prev_covered = int(previous.get("covered_seq") or (latest.get("covered_seq") if latest is not None else 0) or 0)
            prev_turns = int(previous.get("turn_count") or 0)
            budget_low = _summary_budget_low(runtime, conn, runtime.environment, owner_id)
            if latest is not None and not force and not budget_low and (turns - prev_turns) < SUMMARY_STEP_TURNS:
                return None
            rows = conn.execute(
                text(
                    """
                    SELECT seq, role, body FROM app.messages
                    WHERE environment = :environment AND thread_id = :thread_id
                    ORDER BY seq
                    """
                ),
                {"environment": runtime.environment, "thread_id": str(thread_id)},
            ).mappings().all()
            if len(rows) <= SUMMARY_RAW_MESSAGES:
                return None
            new_covered = int(rows[-SUMMARY_RAW_MESSAGES - 1]["seq"])
            if new_covered <= prev_covered:
                return None
            update_reason = reason or ("budget_low" if budget_low else "turns>10" if latest is None else f"turns+{SUMMARY_STEP_TURNS}")
            payload = build_structured_payload(
                previous,
                [dict(row) for row in rows],
                new_covered,
                turns,
                reason=update_reason,
            )
            max_rev = conn.execute(
                text("SELECT COALESCE(max(rev), 0) FROM app.summaries WHERE environment = :environment AND thread_id = :thread_id"),
                {"environment": runtime.environment, "thread_id": str(thread_id)},
            ).scalar_one()
            conn.execute(
                text(
                    """
                    INSERT INTO app.summaries (environment, thread_id, rev, owner_id, covered_seq, source_id, kind, payload)
                    VALUES (:environment, :thread_id, :rev, :owner_id, :covered_seq, '', 'structured', CAST(:payload AS jsonb))
                    """
                ),
                {
                    "environment": runtime.environment,
                    "thread_id": str(thread_id),
                    "rev": int(max_rev) + 1,
                    "owner_id": owner_id,
                    "covered_seq": new_covered,
                    "payload": json.dumps(payload, ensure_ascii=False),
                },
            )
            return payload
    except Exception:
        # 摘要生成失败不影响消息落库，也不推进 covered_seq；下次满足条件会重试。
        return None


def summary_text(payload: dict | None) -> str:
    """作用：把结构化摘要转成给模型看的背景提示；不作为正式业务事实。"""
    if not isinstance(payload, dict):
        return ""
    lines: list[str] = []
    labels = {
        "background": "重要背景",
        "temporary_preferences": "本次旅行临时偏好",
        "unfinished": "未完成事项",
        "exclusions": "排除项",
    }
    for key, label in labels.items():
        entries = [str(item.get("text") or "").strip() for item in (payload.get(key) or []) if isinstance(item, dict)]
        entries = [item for item in entries if item]
        if entries:
            lines.append(f"{label}：" + "；".join(entries[-8:]))
    if not lines:
        return ""
    lines.append("说明：以上是较早对话的增量摘要，仅作背景参考，不是正式业务事实；已确认事实以当前有效版本为准。")
    return "\n".join(lines)


@dataclass
class TravelContext:
    """一轮对话统一使用的旅行上下文视图。"""

    runtime: Any
    environment: str
    owner_id: uuid.UUID
    thread_id: str | None = None
    trip_id: str | None = None
    plan_record: dict | None = None
    draft: dict | None = None
    pending: dict = field(default_factory=dict)
    working: dict = field(default_factory=dict)
    preferences: dict[str, dict] = field(default_factory=dict)
    recent_messages: list[dict] = field(default_factory=list)
    summary: dict | None = None

    @property
    def scope(self) -> str:
        return f"trip:{self.trip_id}" if self.trip_id else "draft"

    @property
    def pending_key(self) -> str | None:
        return self.trip_id or self.thread_id

    @property
    def plan(self) -> dict:
        if isinstance(self.plan_record, dict) and isinstance(self.plan_record.get("plan"), dict):
            return self.plan_record["plan"]
        if isinstance(self.draft, dict):
            return self.draft
        return {}

    @property
    def revision(self) -> int | None:
        if isinstance(self.plan_record, dict) and self.plan_record.get("revision") is not None:
            return int(self.plan_record["revision"])
        return None

    @property
    def city(self) -> str:
        plan = self.plan
        value = str(plan.get("city") or "").strip()
        if value:
            return value
        for key in ("destination", "destination_city", "title"):
            value = str(plan.get(key) or "").strip()
            if value:
                return value
        return ""

    @property
    def dates(self) -> list[str]:
        return [str(item) for item in (self.plan.get("dates") or []) if str(item)]

    @property
    def days(self) -> int:
        try:
            return int(self.plan.get("days") or (len(self.dates) or 1) or 1)
        except (TypeError, ValueError):
            return 1

    @property
    def party_size(self) -> int:
        try:
            return int(self.plan.get("party_size") or 1)
        except (TypeError, ValueError):
            return 1

    @property
    def budget_fen(self) -> int:
        try:
            return int(self.plan.get("budget_fen") or 0)
        except (TypeError, ValueError):
            return 0

    @property
    def activities(self) -> list[dict]:
        return [item for item in (self.plan.get("activities") or []) if isinstance(item, dict)]

    @property
    def active_task(self) -> str | None:
        return self.working.get("active_task")

    @property
    def pending_actions(self) -> dict:
        return self.working.get("pending_actions") or {}

    @property
    def pending_selection(self) -> dict | None:
        action = self.pending_actions.get("selection")
        return action if isinstance(action, dict) else None

    @property
    def tasks(self) -> dict:
        return self.working.get("tasks") or {}

    def plan_snapshot(self) -> dict:
        """作用：给火车/酒店/高德等模块传入的只读旅行事实快照。
        输出：正式计划或草案字段。
        """
        plan = self.plan
        return {
            "city": self.city,
            "dates": self.dates,
            "days": self.days,
            "party_size": self.party_size,
            "budget_fen": self.budget_fen,
            "activities": self.activities,
        } if plan else {}

    def task(self, name: str | None) -> dict | None:
        if not name:
            return None
        task = self.tasks.get(name)
        return task if isinstance(task, dict) else None

    def candidate_list(self, task_name: str | None = None) -> list[dict]:
        task = self.task(task_name or self.active_task)
        return ordered_candidates(task)

    def next_query_id(self) -> str:
        return f"q-{uuid.uuid4().hex[:12]}"

    def preference_value(self, key: str) -> str:
        item = self.preferences.get(key)
        return str((item or {}).get("value") or "").strip()

    def save_task(self, task_name: str, task: dict, *, expected_version: int | None = None) -> dict | None:
        """作用：CAS 保存单个任务状态，其他任务保持不变。
        输入：任务名、任务字典、可选的期望版本（旧快照）。
        输出：保存后的任务；版本冲突返回 None。
        """
        return ContextManager.save_task(self, task_name, task, expected_version=expected_version)

    def clear_task(self, task_name: str) -> bool:
        return ContextManager.clear_task(self, task_name)

    def set_pending_action(self, action: dict, key: str = "selection") -> dict:
        return ContextManager.set_pending_action(self, key, action)

    def clear_pending_action(self, key: str = "selection") -> dict | None:
        return ContextManager.clear_pending_action(self, key)

    def refresh_working(self) -> None:
        if self.thread_id is not None:
            self.working = _read_working(self.runtime, self.owner_id, self.thread_id, self.scope)
        else:
            self.working = _read_working(self.runtime, self.owner_id, None, self.scope)


class ContextManager:
    """统一上下文入口。"""

    @staticmethod
    def load(
        runtime,
        owner_id,
        *,
        thread_id=None,
        trip_id=None,
        history_limit: int | None = None,
        spoken: str = "",
    ) -> TravelContext:
        """作用：读取一轮对话所需的统一上下文。
        输入：runtime、owner_id、可选 thread_id / trip_id、历史窗口和用户原话。
        输出：TravelContext。
        """
        tid = str(thread_id) if thread_id else None
        trip = str(trip_id) if trip_id else None
        plan_record = None
        draft = None
        pending: dict = {}
        if trip:
            try:
                from app.services.plans import read_plan

                plan_record = read_plan(runtime.engine, owner_id, runtime.environment, uuid.UUID(trip))
            except Exception:
                plan_record = None
            pending = read_pending(runtime, owner_id, trip) or {}
        elif tid:
            draft = read_pending_draft(runtime, owner_id, tid)
            pending = read_pending(runtime, owner_id, tid) or {}
        # 线程本身绑定了旅行时，以绑定为准；草案阶段 trip_id 为空仍继续读取 draft。
        if tid and not trip:
            try:
                with runtime.engine.begin() as conn:
                    bind_user(conn, owner_id, runtime.environment)
                    row = conn.execute(
                        text("SELECT trip_id FROM app.threads WHERE environment = :environment AND id = :id"),
                        {"environment": runtime.environment, "id": tid},
                    ).mappings().first()
                if row is not None and row.get("trip_id"):
                    trip = str(row["trip_id"])
                    tid = str(row["id"]) if row.get("id") else tid
            except Exception:
                pass
        scope = f"trip:{trip}" if trip else "draft"
        working = _read_working(runtime, owner_id, tid, scope) if tid else {"active_task": None, "tasks": {}, "pending_actions": {}, "version": 0}
        preferences = ContextManager._load_preferences(runtime, owner_id, trip_uuid=trip)
        memory = ContextManager.thread_memory(runtime, owner_id, tid, spoken=spoken, limit=history_limit)
        messages = memory.get("messages") or []
        summary = memory.get("summary")
        return TravelContext(
            runtime=runtime,
            environment=runtime.environment,
            owner_id=owner_id,
            thread_id=tid,
            trip_id=trip,
            plan_record=plan_record,
            draft=draft,
            pending=pending,
            working=working,
            preferences=preferences,
            recent_messages=messages,
            summary=summary,
        )

    @staticmethod
    def _load_preferences(runtime, owner_id, *, trip_uuid: str | None = None) -> dict[str, dict]:
        """作用：按用途读取当前有效偏好；草案阶段只读长期偏好。"""
        out: dict[str, dict] = {}
        try:
            with runtime.engine.begin() as conn:
                bind_user(conn, owner_id, runtime.environment)
                params: dict[str, Any] = {"environment": runtime.environment}
                if trip_uuid:
                    params["trip"] = trip_uuid
                    rows = conn.execute(
                        text(
                            """
                            SELECT key, value, scope, version, source_ref
                            FROM app.memories
                            WHERE environment = :environment AND state = 'active'
                              AND (scope = 'long_term' OR (scope = 'trip' AND trip_id = CAST(:trip AS uuid)))
                              AND (expires_at IS NULL OR expires_at > now())
                            ORDER BY version DESC
                            """
                        ),
                        params,
                    ).mappings().all()
                else:
                    rows = conn.execute(
                        text(
                            """
                            SELECT key, value, scope, version, source_ref
                            FROM app.memories
                            WHERE environment = :environment AND state = 'active' AND scope = 'long_term'
                              AND (expires_at IS NULL OR expires_at > now())
                            ORDER BY version DESC
                            """
                        ),
                        params,
                    ).mappings().all()
            for row in rows:
                key = str(row.get("key") or "")
                if not key:
                    continue
                current = out.get(key)
                if current is None or str(row.get("scope")) == "trip":
                    out[key] = {
                        "key": key,
                        "value": str(row.get("value") or ""),
                        "scope": row.get("scope"),
                        "version": row.get("version"),
                        "source_ref": row.get("source_ref"),
                    }
        except Exception:
            pass
        return out

    @staticmethod
    def recent_messages(runtime, owner_id, thread_id, limit: int = HISTORY_DEFAULT, covered_seq: int = 0, spoken: str = "") -> list[dict]:
        """作用：读取模型需要的最近消息；默认 12 条，有摘要缺口或上下文需求时扩到 20 条。
        输入：runtime、owner_id、thread_id、limit、摘要覆盖到 covered_seq、用户原话。
        输出：按时间正序的消息列表（带 seq）。
        """
        return ContextManager.thread_memory(
            runtime, owner_id, thread_id, spoken=spoken, limit=limit, covered_seq=covered_seq
        ).get("messages") or []

    @staticmethod
    def thread_memory(
        runtime,
        owner_id,
        thread_id,
        *,
        spoken: str = "",
        limit: int | None = None,
        covered_seq: int | None = None,
    ) -> dict:
        """作用：一次读取结构化摘要与最近消息窗口，并保证两者之间不漏消息。
        输入：runtime、owner_id、thread_id、spoken、limit、可选 covered_seq 覆盖。
        输出：{"summary", "messages", "window", "summary_covered_seq"}。
        """
        empty = {"summary": None, "messages": [], "window": 0, "summary_covered_seq": 0}
        if thread_id is None:
            return empty
        base = history_limit_for(spoken, base=(int(limit) if limit else HISTORY_DEFAULT))
        base = max(1, min(HISTORY_EXPANDED, base))
        try:
            with runtime.engine.begin() as conn:
                bind_user(conn, owner_id, runtime.environment)
                summary_row = conn.execute(
                    text(
                        """
                        SELECT covered_seq, payload FROM app.summaries
                        WHERE environment = :environment AND thread_id = :thread_id
                          AND owner_id = :owner_id AND kind = 'structured'
                        ORDER BY rev DESC LIMIT 1
                        """
                    ),
                    {"environment": runtime.environment, "thread_id": str(thread_id), "owner_id": owner_id},
                ).mappings().first()
                payload = _load_json_payload(summary_row.get("payload")) if summary_row is not None else {}
                summary_covered = int((payload.get("covered_seq") if payload else None) or (summary_row.get("covered_seq") if summary_row else 0) or 0)
                if covered_seq is not None:
                    summary_covered = int(covered_seq or 0)
                rows = conn.execute(
                    text(
                        """
                        SELECT seq, role, body, persona, card_json FROM app.messages
                        WHERE environment = :environment AND thread_id = :thread_id
                        ORDER BY seq DESC LIMIT :limit
                        """
                    ),
                    {"environment": runtime.environment, "thread_id": str(thread_id), "limit": HISTORY_EXPANDED},
                ).mappings().all()
        except Exception:
            return empty
        rows = list(reversed(rows))
        if not rows:
            return {"summary": payload or None, "messages": [], "window": 0, "summary_covered_seq": summary_covered}
        window = base
        if summary_covered:
            uncovered = [row for row in rows if int(row["seq"]) > summary_covered]
            if not uncovered:
                window = min(len(rows), base)
            else:
                first_uncovered_seq = int(uncovered[0]["seq"])
                # 摘要覆盖范围与最近窗口之间出现缺口时，扩展到 20 条补齐，避免丢轮次。
                if first_uncovered_seq > summary_covered + 1 and len(uncovered) > base:
                    window = HISTORY_EXPANDED
                elif first_uncovered_seq > summary_covered + 1:
                    window = HISTORY_EXPANDED
        selected = rows[-window:] if window < len(rows) else rows
        messages = [
            {
                "seq": row["seq"],
                "role": row["role"],
                "text": str(row["body"] or "")[:400],
                "persona": row.get("persona"),
                "card": row.get("card_json"),
            }
            for row in selected
        ]
        return {
            "summary": payload or None,
            "messages": messages,
            "window": window,
            "summary_covered_seq": summary_covered,
        }

    @staticmethod
    def invalidate_summary_values(runtime, owner_id, values) -> int:
        """作用：用户删除/撤回偏好后，让包含旧值的结构化摘要引用同步失效。
        输入：runtime、owner_id、被撤销的旧值列表。
        输出：更新后的摘要行数。
        """
        cleaned = [str(item).strip() for item in (values or []) if len(str(item).strip()) >= 2]
        if not cleaned:
            return 0
        updated = 0
        try:
            with runtime.engine.begin() as conn:
                bind_user(conn, owner_id, runtime.environment)
                rows = conn.execute(
                    text(
                        """
                        SELECT DISTINCT ON (thread_id) thread_id, covered_seq, payload
                        FROM app.summaries
                        WHERE environment = :environment AND owner_id = :owner_id AND kind = 'structured'
                        ORDER BY thread_id, rev DESC
                        """
                    ),
                    {"environment": runtime.environment, "owner_id": owner_id},
                ).mappings().all()
                for row in rows:
                    payload = _load_json_payload(row.get("payload"))
                    if not payload:
                        continue
                    changed = False
                    for category in _SUMMARY_CATEGORIES:
                        entries = [item for item in (payload.get(category) or []) if isinstance(item, dict)]
                        kept = []
                        for item in entries:
                            text_val = str(item.get("text") or "")
                            if any(value in text_val for value in cleaned):
                                changed = True
                                continue
                            kept.append(item)
                        payload[category] = kept
                    if not changed:
                        continue
                    max_rev = conn.execute(
                        text(
                            """
                            SELECT COALESCE(max(rev), 0) FROM app.summaries
                            WHERE environment = :environment AND thread_id = :thread_id
                            """
                        ),
                        {"environment": runtime.environment, "thread_id": row["thread_id"]},
                    ).scalar_one()
                    payload["invalidated_values"] = sorted(set(list(payload.get("invalidated_values") or []) + cleaned))
                    conn.execute(
                        text(
                            """
                            INSERT INTO app.summaries (environment, thread_id, rev, owner_id, covered_seq, source_id, kind, payload)
                            VALUES (:environment, :thread_id, :rev, :owner_id, :covered_seq, '', 'structured', CAST(:payload AS jsonb))
                            """
                        ),
                        {
                            "environment": runtime.environment,
                            "thread_id": row["thread_id"],
                            "rev": int(max_rev) + 1,
                            "owner_id": owner_id,
                            "covered_seq": int(row.get("covered_seq") or payload.get("covered_seq") or 0),
                            "payload": json.dumps(payload, ensure_ascii=False),
                        },
                    )
                    updated += 1
        except Exception:
            return updated
        return updated

    @staticmethod
    def save_task(ctx: TravelContext, task_name: str, task: dict, *, expected_version: int | None = None) -> dict | None:
        runtime = ctx.runtime
        now_iso = _now_iso(runtime)
        now_epoch = _now_epoch(runtime)

        def mutate(doc: dict):
            # 只更新目标任务字段；同任务版本不匹配则拒绝旧快照覆盖。
            tasks = doc.setdefault("tasks", {})
            existing = tasks.get(task_name) if isinstance(tasks.get(task_name), dict) else None
            if expected_version is not None:
                current_version = int(existing.get("version") or 0) if existing else 0
                if current_version != int(expected_version):
                    return _STALE, False, False
            new_task = dict(task)
            new_task["task"] = task_name
            new_task["version"] = (int(existing.get("version") or 0) if existing else 0) + 1
            new_task["created_at"] = (existing or {}).get("created_at") or task.get("created_at") or now_iso
            new_task["updated_at"] = now_iso
            new_task.setdefault("query_id", f"q-{uuid.uuid4().hex[:12]}")
            new_task.setdefault("selected_ids", [])
            new_task.setdefault("displayed_ids", [])
            new_task.setdefault("cursor", 0)
            new_task.setdefault("conditions", {})
            new_task.setdefault("pending_ask", "")
            if new_task.get("expires_at") is None:
                new_task["expires_at"] = now_epoch + WORKING_TTL
            tasks[task_name] = new_task
            doc["active_task"] = task_name
            return new_task, True, True

        saved = _mutate(runtime, ctx.owner_id, ctx.thread_id, ctx.scope, mutate)
        if saved is not None:
            ctx.working.setdefault("tasks", {})[task_name] = saved
            ctx.working["active_task"] = task_name
        return saved

    @staticmethod
    def clear_task(ctx: TravelContext, task_name: str) -> bool:
        def mutate(doc: dict):
            tasks = doc.setdefault("tasks", {})
            changed = task_name in tasks
            tasks.pop(task_name, None)
            if doc.get("active_task") == task_name:
                doc["active_task"] = next(iter(tasks.keys()), None)
            return changed, changed, changed

        result = _mutate(ctx.runtime, ctx.owner_id, ctx.thread_id, ctx.scope, mutate)
        if result:
            ctx.working.get("tasks", {}).pop(task_name, None)
            if ctx.working.get("active_task") == task_name:
                ctx.working["active_task"] = next(iter(ctx.working.get("tasks", {}).keys()), None)
        return bool(result)

    @staticmethod
    def set_pending_action(ctx: TravelContext, key: str, action: dict) -> dict:
        now_epoch = _now_epoch(ctx.runtime)
        payload = dict(action)
        payload.setdefault("created_at", _now_iso(ctx.runtime))
        payload.setdefault("expires_at", now_epoch + WORKING_TTL)

        def mutate(doc: dict):
            actions = doc.setdefault("pending_actions", {})
            actions[key] = payload
            return payload, True, True

        saved = _mutate(ctx.runtime, ctx.owner_id, ctx.thread_id, ctx.scope, mutate)
        ctx.working.setdefault("pending_actions", {})[key] = saved or payload
        return saved or payload

    @staticmethod
    def clear_pending_action(ctx: TravelContext, key: str = "selection") -> dict | None:
        removed: list[dict] = []

        def mutate(doc: dict):
            actions = doc.setdefault("pending_actions", {})
            got = actions.pop(key, None)
            removed.append(got if isinstance(got, dict) else None)
            changed = got is not None
            return got, changed, changed

        result = _mutate(ctx.runtime, ctx.owner_id, ctx.thread_id, ctx.scope, mutate)
        if result is not None:
            ctx.working.get("pending_actions", {}).pop(key, None)
        return result if isinstance(result, dict) else None

    @staticmethod
    def set_active_task(ctx: TravelContext, task_name: str | None) -> None:
        def mutate(doc: dict):
            changed = doc.get("active_task") != task_name
            doc["active_task"] = task_name if task_name in (doc.get("tasks") or {}) else None
            return doc.get("active_task"), changed, changed

        _mutate(ctx.runtime, ctx.owner_id, ctx.thread_id, ctx.scope, mutate)
        ctx.working["active_task"] = task_name

    @staticmethod
    def migrate_draft_tasks(runtime, owner_id, thread_id, trip_id) -> int:
        """作用：草案确认成正式旅行后，把草案范围的工作记忆迁移到旅行范围。
        输入：runtime、owner_id、thread_id、trip_id。
        输出：迁移的任务数量。
        """
        tid = str(thread_id) if thread_id else None
        trip = str(trip_id) if trip_id else None
        if not tid or not trip:
            return 0
        source = _read_working(runtime, owner_id, tid, "draft")
        if not (source.get("tasks") or source.get("pending_actions")):
            _delete_working(runtime, owner_id, tid, "draft")
            return 0
        target_scope = f"trip:{trip}"
        migrated = {"count": 0}

        def mutate(doc: dict):
            tasks = doc.setdefault("tasks", {})
            actions = doc.setdefault("pending_actions", {})
            count = 0
            for name, task in (source.get("tasks") or {}).items():
                if not isinstance(task, dict):
                    continue
                current = tasks.get(name)
                # 目标范围已有更新的状态时保留目标版本，避免草案旧快照覆盖。
                if isinstance(current, dict):
                    try:
                        if float(current.get("updated_at") or "") and str(current.get("updated_at")) >= str(task.get("updated_at")):
                            continue
                    except Exception:
                        if int(current.get("version") or 0) >= int(task.get("version") or 0):
                            continue
                copied = dict(task)
                copied["version"] = int((current or {}).get("version") or 0) + 1
                copied["migrated_from"] = f"draft:{tid}"
                tasks[name] = copied
                count += 1
            for name, action in (source.get("pending_actions") or {}).items():
                if isinstance(action, dict) and name not in actions:
                    actions[name] = dict(action)
            if not doc.get("active_task") and tasks:
                doc["active_task"] = next(iter(tasks.keys()))
            migrated["count"] = count
            return count, True, True

        result = _mutate(runtime, owner_id, tid, target_scope, mutate)
        _delete_working(runtime, owner_id, tid, "draft")
        return int(result or migrated["count"] or 0)

    @staticmethod
    def revision_of(ctx: TravelContext) -> int | None:
        return ctx.revision


def active_activity_names(ctx: TravelContext) -> list[str]:
    """作用：返回行程/草案里已有的地点名，供推荐去重。
    输入：ctx。
    输出：名称列表。
    """
    names = []
    for item in ctx.activities:
        if item.get("status") == "cancelled":
            continue
        for key in ("name", "place"):
            value = str(item.get(key) or "").strip()
            if value and value not in names:
                names.append(value)
    return names
