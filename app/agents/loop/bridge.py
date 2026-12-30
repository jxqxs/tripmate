"""伴侣页上的只读循环。默认关闭。确认和拒绝不走这里。"""
from __future__ import annotations

import os
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from app.agents.loop.core import Scope, Session, run_turn
from app.agents.loop.gateway import Gateway
from app.agents.loop.port import ProjectPort
from app.agents.loop.scope import companion_loop_on, expected_tasks, loop_request, old_path
from app.agents.loop.settle import Next, Outcome, decide
from app.agents.loop.simulate import SimulatedSend
from app.agents.loop.store import load_loop, remember_thread, save_loop
from app.agents.loop.transport import ToolTransport
from app.agents.planner.service import create_proposal
from app.services.pending_cards import merge_pending, read_pending
from app.services.plans import read_plan
from app.services.trips import TripError


def loop_branch(spoken: str, trip_id, follow: bool = False) -> bool:
    """作用：判断这一轮是否走只读工具循环。
    输入：spoken 为用户原话；trip_id 为当前行程；follow 表示上一轮循环正在等用户补充时间或目标。
    输出：应该进入循环时为 True。
    """
    if not companion_loop_on() or trip_id is None or old_path(spoken):
        return False
    return loop_request(spoken) or bool(follow)  # 普通聊天和推荐问题交回正常对话


def _model(turn: int | None = None, thread: str = ""):
    if str(os.environ.get("TM_COMPANION_LOOP_SIM") or "") == "1":
        return Gateway(SimulatedSend(), enabled=True, limit=6), "simulated"
    if str(os.environ.get("TM_AGENT_LOOP_LIVE") or "") == "1":
        base = (os.environ.get("DASHSCOPE_BASE_URL") or "").strip()
        key = (os.environ.get("DASHSCOPE_API_KEY") or "").strip()
        model_name = (os.environ.get("TM_COMPANION_LOOP_MODEL") or "qwen-plus").strip()
        if not base or not key or model_name != "qwen-plus":
            raise TripError(503, "LOOP_MODEL")
        from app.agents.loop.transport import live_ledger_path

        ledger = live_ledger_path()
        if ledger is None or turn is None:
            raise TripError(503, "LOOP_MODEL")
        try:
            budget = int(os.environ.get("TM_AGENT_LOOP_BUDGET") or "0")
        except ValueError:
            budget = 0
        per_turn = 6
        transport = ToolTransport(
            base,
            key,
            model_name,
            ledger=ledger,
            turn=turn,
            thread=thread,
            per_turn=per_turn,
            total=min(18, max(0, budget)),
        )
        return Gateway(transport, enabled=True, limit=per_turn), "live"
    raise TripError(503, "LOOP_MODEL")


def _runtime_now(runtime) -> datetime:
    clock = getattr(runtime, "clock", None)
    if callable(clock):
        moment = clock()
        if isinstance(moment, datetime) and moment.tzinfo is not None and moment.utcoffset() is not None:
            return moment
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def _stable_focus(port: ProjectPort, saved: dict, plan: dict, scope: Scope, now: datetime) -> dict:
    focus = dict(saved.get("focus") or {})
    slot = focus.get("slot")
    stable = str(focus.get("stable") or "")
    if slot not in ("time", "activity", "source") or not stable:
        return {}
    for key in ("user", "trip", "thread"):
        if str(focus.get(key) or "") != str(getattr(scope, key)):
            return {}
    try:
        expires = datetime.fromisoformat(str(focus.get("expires") or ""))
    except ValueError:
        return {}
    if expires.tzinfo is None or expires.utcoffset() is None:
        return {}
    # Keep an expired focus for the core loop to reject with EXPIRED and clear.
    # Rebind only from the stable server ID, never from the current list position.
    aliases = [alias for alias, real in port.activity_alias.items() if real == stable]
    if len(aliases) == 1:
        alias = aliases[0]
        current = next((item for item in plan.get("activities") or [] if item.get("id") == alias), None)
        if current is None:
            return {}
    else:
        # Keep enough server-side focus to explain a deleted/replaced target; never bind an
        # existing alias that now points at a different activity.
        saved_alias = str(focus.get("alias") or focus.get("target") or "")
        if saved_alias and saved_alias not in port.activity_alias and len(saved_alias) <= 80 and saved_alias == saved_alias.strip():
            alias = saved_alias
        else:
            alias = "a_missing"
            suffix = 1
            while alias in port.activity_alias:
                suffix += 1
                alias = f"a_missing_{suffix}"
    revision = focus.get("revision")
    if type(revision) is not int or revision < 0:
        return {}
    return {
        "slot": slot,
        "target": alias,
        "stable": stable,
        "revision": revision,
        "user": str(scope.user),
        "trip": str(scope.trip),
        "thread": str(scope.thread),
        "expires": expires.isoformat(),
    }


def _outcomes(expected, cards, notes, focus) -> tuple[Outcome, ...]:
    rows = []
    if "plan" in (expected or ()) and (any(card.get("domain") == "plan" for card in cards) or "plan" in notes):
        preview = any(card.get("domain") == "plan" for card in cards)
        rows.append(Outcome("plan", "preview" if preview else "ask", True, True, True))
    if "journal" in (expected or ()) and (any(card.get("domain") == "journal" for card in cards) or "journal" in notes):
        preview = any(card.get("domain") == "journal" for card in cards)
        rows.append(Outcome("journal", "preview" if preview else "ask", True, True, True))
    return tuple(rows)


async def run_companion_loop(runtime, owner_id, trip_id, thread_id, spoken: str, key: str) -> dict:
    thread = str(thread_id)
    saved = load_loop(runtime, owner_id, trip_id, thread)
    port = ProjectPort(runtime, owner_id, trip_id, thread)
    scope = Scope(str(owner_id), str(trip_id), thread)
    plan = port.itinerary(scope)
    now = _runtime_now(runtime)
    session = Session(scope)
    session.focus = _stable_focus(port, saved, plan, scope, now)
    turn = None
    if str(os.environ.get("TM_COMPANION_LOOP_SIM") or "") != "1" and str(os.environ.get("TM_AGENT_LOOP_LIVE") or "") == "1":
        # Validate live configuration before consuming a server-side turn slot.
        base = (os.environ.get("DASHSCOPE_BASE_URL") or "").strip()
        # Keep the caller's idempotency key separate from provider configuration.
        has_provider_key = bool((os.environ.get("DASHSCOPE_API_KEY") or "").strip())
        model_name = (os.environ.get("TM_COMPANION_LOOP_MODEL") or "qwen-plus").strip()
        from app.agents.loop.limit import Denied, begin_turn
        from app.agents.loop.transport import live_ledger_path

        ledger = live_ledger_path()
        if not base or not has_provider_key or model_name != "qwen-plus" or ledger is None:
            raise TripError(503, "LOOP_MODEL")
        try:
            turn = begin_turn(ledger, thread=thread)
        except Denied:
            raise TripError(503, "LOOP_MODEL") from None
    model, source = _model(turn, thread)

    def settle(*, cards, notes, focus, plan, sources, trace):
        view = plan or port.itinerary(scope)
        expected = expected_tasks(spoken, {**(saved.get("focus") or {}), **(focus or {})}, view.get("activities") or [])
        decision = decide(expected, _outcomes(expected, cards, notes, focus), context_valid=True)
        if decision == Next.RETURN:
            return "return"
        if decision == Next.STOP:
            return "stop"
        return "wait"

    result = run_turn(session, scope, spoken, model, port, max_steps=6, settle=settle, now=now)
    stable = ""
    if session.focus.get("target"):
        stable = str(session.focus.get("stable") or "") or port.activity_alias.get(str(session.focus.get("target")), "")
    focus = {}
    revision = session.focus.get("revision")
    if stable and session.focus.get("slot") and type(revision) is int and revision >= 0:
        focus = {
            "slot": session.focus.get("slot"),
            "alias": session.focus.get("target"),
            "stable": stable,
            "revision": revision,
            "user": str(scope.user),
            "trip": str(scope.trip),
            "thread": str(scope.thread),
            "expires": session.focus.get("expires"),
        }
    if (not focus and result.get("status") == "ask"
            and any(t.get("tool") == "preview_move" and t.get("outcome") == "STALE"
                    for t in result.get("trace") or [])):
        # Stale context does not create a new pending time request.
        result = {**result, "status": "stopped", "reason": "STALE"}
    staged = _stage(runtime, owner_id, trip_id, key, port, result)
    if staged.get("plan_issue"):
        # A valid independent journal preview may still be shown.
        other = staged.get("journal_card")
        issue = staged["plan_issue"]
        messages = ["行程已变化，请刷新后重新选择活动和时间。" if issue == "STALE"
                    else "本次没有生成行程提案，请重新核对行程。"]
        if other:
            messages.append(other.get("summary") or "手账提案仍可单独确认。")
        elif focus.get("slot") == "source":
            messages.append("你想加入哪条记录？")
        result = {**result, "messages": messages, "status": "preview" if other else "stopped", "reason": issue}
        if focus.get("slot") in ("time", "activity"):
            focus = {}
    stale_trace = any(
        step.get("tool") == "preview_move" and step.get("outcome") == "STALE"
        for step in result.get("trace") or []
    )
    if stale_trace or staged.get("plan_issue") == "STALE":
        # 失效追问不能继续冒充“等待时间”；只清旧追问，保留独立卡片。
        prior_pending = read_pending(runtime, owner_id, trip_id) or {}
        if prior_pending.get("ask") in ("time", "activity") or prior_pending.get("spoken"):
            pending = prior_pending.copy()
            pending.pop("ask", None)
            pending.pop("spoken", None)
            if not merge_pending(runtime, owner_id, trip_id, prior_pending, pending):
                raise TripError(409, "PENDING_CHANGED")
    save_loop(
        runtime,
        owner_id,
        trip_id,
        str(thread_id),
        {"focus": focus, "branch": "loop", "source": source, "trace": result.get("trace") or [], "status": result.get("status")},
    )
    remember_thread(runtime, owner_id, trip_id, str(thread_id))
    text = " ".join(result.get("messages") or []) or "这一轮没有可采用的改动。"
    view = {
        "action": staged.get("action") or ("plan.ask" if result.get("status") == "ask" else "chat"),
        "text": text,
        "branch": "loop",
        "model_source": source,
        "needs_confirm": bool(staged.get("proposal") or staged.get("journal_card")),
        "server_return": any(step.get("server_return") for step in result.get("trace") or []),
        "loop_status": result.get("status"),
        "loop_reason": result.get("reason"),
    }
    if staged.get("proposal"):
        view["proposal"] = staged["proposal"]
    if staged.get("journal_card"):
        view["journal_card"] = staged["journal_card"]
    route_details = (result.get("details") or {}).get("route")
    if route_details:
        view["route_details"] = route_details
    return view


def _stage(runtime, owner_id, trip_id, key: str, port: ProjectPort, result: dict) -> dict:
    prior_pending = read_pending(runtime, owner_id, trip_id) or {}
    pending = prior_pending.copy()
    action = ""
    proposal = None
    journal_card = None
    plan_issue = None
    current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    for card in result.get("cards") or []:
        if card.get("domain") == "plan":
            revision = card.get("revision")
            real = port.activity_alias.get(str(card.get("target") or ""))
            if (not real or type(revision) is not int or revision < 0 or not current
                    or type(current.get("revision")) is not int or current["revision"] != revision):
                plan_issue = "STALE"
                continue
            try:
                created = create_proposal(
                    runtime,
                    owner_id,
                    trip_id,
                    f"{key}-loop-plan",
                    {"base_revision": revision, "goal": {"keep_locks": True, "reschedule": {"activity_id": real, "start": card.get("start")}}},
                )
            except TripError as exc:
                if exc.status == 409 and exc.code == "VERSION_CONFLICT":
                    plan_issue = "STALE"
                    continue
                raise
            if created.get("status") != "needs_confirmation":
                plan_issue = "PLAN_UNAVAILABLE"
                continue
            if type(created.get("base_revision")) is not int or created["base_revision"] != revision:
                plan_issue = "STALE"
                continue
            proposal = {
                "proposal_id": created["proposal_id"],
                "preview_ref": created["preview_ref"],
                "base_revision": created["base_revision"],
                "summary": card.get("summary"),
            }
            pending["proposal"] = proposal
            # 改期卡已经产出，上一轮“等几点”的追问子任务已完成，不能作为残留状态留下。
            pending.pop("ask", None)
            pending.pop("spoken", None)
            action = "plan.propose"
        if card.get("domain") == "journal":
            includes = [op.get("source") for op in card.get("ops") or [] if op.get("op") == "journal.include"]
            sources = []
            for alias in includes:
                real = port.source_alias.get(str(alias))
                if real:
                    sources.append(
                        {
                            "alias": alias,
                            "source": real,
                            "version": port.source_versions.get(real, "1"),
                        }
                    )
            existing = pending.get("journal_card") or {}
            same = (
                existing.get("status") == "pending"
                and [str(item.get("source") or "") for item in existing.get("sources") or []]
                == [str(item.get("source") or "") for item in sources]
                and [str(item.get("version") or "") for item in existing.get("sources") or []]
                == [str(item.get("version") or "") for item in sources]
            )
            if same:
                journal_card = existing
            else:
                journal_card = {
                    "card_id": str(uuid.uuid4()),
                    "summary": card.get("summary") or "加入指定来源并生成手账",
                    "sources": sources,
                    "status": "pending",
                    "revision": card.get("revision"),
                }
                pending["journal_card"] = journal_card
                pending.pop("ask", None)
                pending.pop("spoken", None)
            action = "plan.propose" if proposal else "journal.preview"
    if proposal or journal_card or result.get("status") == "ask":
        if result.get("status") == "ask":
            pending["ask"] = "time"
            if not pending.get("journal_card") and not pending.get("proposal"):
                pending["spoken"] = ""
        if not merge_pending(runtime, owner_id, trip_id, prior_pending, pending):
            raise TripError(409, "PENDING_CHANGED")
    return {"action": action, "proposal": proposal, "journal_card": journal_card, "plan_issue": plan_issue}
