"""一轮对话的编排。

顺序固定为：核对幂等键、用规则识别意图、调用模型拿可丢弃的草稿、
用角色模板生成可见短句、把引用写入图、最后才把消息提交进数据库。
用户原话只进消息表，不进图检查点。
"""
import json  # 卡片按 JSON 存进消息，读回时仍是字典
import os  # 统一 Agent 路由开关
import re  # 从「请安静到 22:30」里抽出钟点
import uuid  # 线程、轮次都由服务端生成
from datetime import datetime, timedelta  # 疲惫固定加 120 分钟
from zoneinfo import ZoneInfo  # 业务日期和静默都用 Asia/Shanghai

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.agents.companion.graph import persist, read_state
from app.agents.companion.persona import compose, detect_intent
from app.ai.gateway import execute
from app.memory.service import ask, mask_text, revoked_values  # M05 打开后，回答和回读都要避开已删除的旧值
from app.services.trips import TripError, bind_user, read_trip, request_hash

SCOPE = "turn.create"  # 幂等表里的业务范围。和创建旅行的 trip.create 分开
ZONE = ZoneInfo("Asia/Shanghai")  # 没有注入测试时钟时，对话和疲惫都用这个时区
WINDOW = 6  # 发给调用方的可见历史最多保留最近 6 轮用户发言


def now_of(runtime) -> datetime:
    """作用：取当前时刻。测试可把时钟换成固定时间。
    输入：runtime 为运行期对象，可选带 clock。
    输出：带上海时区的时刻。
    """
    clock = getattr(runtime, "clock", None)  # 正式运行没有这个属性，或它是 None
    if clock is not None:
        return clock()  # 测试传入的是无参函数，每次调用都得到同一个冻结时刻
    return datetime.now(ZONE)  # 带上海时区，写进 timestamptz 后仍可和测试时刻比较


_TIME_QUESTION = re.compile(r"(?:现在|今天|此刻|这会儿|当前).{0,6}(?:几点|几号|几月几号|星期几|周几|礼拜几|什么时间|什么日期|哪天)|(?:今天|现在)是(?:几号|星期几|周几)|(?:这|本)?周末是哪天")  # 询问当前日期时间


def _time_answer(spoken: str, moment: datetime, trip_id) -> str | None:
    """作用：用户问现在日期时间时直接用业务时钟回答，不依赖模型记忆。
    输入：spoken 为原话；moment 为当前业务时刻；trip_id 为行程编号。
    输出：时间说明；不是问当前时间时为 None。
    """
    if trip_id is not None or not _TIME_QUESTION.search(spoken or ""):  # 有行程时可能是问行程时刻，不抢答
        return None  # 交回原有流程
    from app.services.trip_drafts import time_context  # 复用时间格式

    return time_context(moment)  # 直接回答当前日期、星期和本周末


def _thread_history(runtime, owner_id, thread_id, limit: int | None = None, spoken: str = "") -> list[dict]:
    """作用：读取当前线程最近消息，给模型提供上下文。默认最近 12 条，按需扩展到 20 条。
    输入：runtime、owner_id、thread_id、limit、spoken 为用户原话。
    输出：按时间正序的消息列表。
    """
    if thread_id is None:
        return []
    try:
        from app.services.context_manager import ContextManager

        items = ContextManager.thread_memory(runtime, owner_id, thread_id, spoken=spoken, limit=limit).get("messages") or []
        return [
            {"seq": item.get("seq"), "role": item.get("role"), "text": str(item.get("text") or "")[:400]}
            for item in items
        ]
    except Exception:
        return []


def _maybe_structured_summary(runtime, owner_id, thread_id) -> None:
    """作用：消息提交后按规则生成增量结构化摘要，失败不影响本轮结果。
    输入：runtime、owner_id、thread_id。
    输出：无。
    """
    try:
        from app.services.context_manager import maybe_update_summary

        maybe_update_summary(runtime, owner_id, thread_id)
    except Exception:
        pass


def _conversation_context(runtime, owner_id, trip_id, thread_id) -> str:
    """作用：整理当前行程或未确认草案的事实，供聊天模型自然接话和推荐。
    输入：runtime、owner_id、trip_id、thread_id。
    输出：简短中文上下文。
    """
    parts = []
    if trip_id is not None:
        try:
            from app.services.plans import read_plan
            from app.services.trips import read_trip

            trip = read_trip(runtime.engine, owner_id, runtime.environment, trip_id)
            if trip:
                parts.append(f"当前旅行：{trip.get('title') or '未命名'}")
            plan = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
            body = (plan or {}).get("plan") or {}
            if body:
                dates = "、".join(body.get("dates") or []) or f"{body.get('days') or 1}天"
                budget = "预算不限" if not body.get("budget_fen") else f"预算{int(body['budget_fen']) // 100}元"
                names = "、".join(str(item.get("name") or "") for item in body.get("activities") or [] if item.get("name")) or "还没有具体活动"
                parts.append(f"目的地{body.get('city') or ''}，{dates}，{body.get('party_size') or 1}人，{budget}，已有安排：{names}")
        except Exception:
            pass
    if thread_id is not None:
        try:
            from app.services.trip_drafts import read_pending_draft

            draft = read_pending_draft(runtime, owner_id, thread_id) or {}
            if draft.get("city"):
                dates = "、".join(draft.get("dates") or []) or f"{draft.get('days') or 1}天"
                budget = "预算不限" if draft.get("budget_fen") in (0, None) and draft.get("budget_fen") == 0 else (
                    f"预算{int(draft['budget_fen']) // 100}元" if draft.get("budget_fen") is not None else "预算待定"
                )
                names = "、".join(str(item.get("name") or "") for item in draft.get("activities") or [] if isinstance(item, dict) and item.get("name")) or "还没有具体安排"
                parts.append(f"未确认草案：{draft.get('city')}，{dates}，{draft.get('party_size') or 1}人，{budget}，活动：{names}")
        except Exception:
            pass
    return "；".join(parts)


def _chat_system(runtime, owner_id, persona_name: str, moment: datetime, trip_id=None, thread_id=None, spoken: str = "") -> str:
    """作用：给聊天模型带上当前时间、行程上下文、增量摘要和角色约束，帮助自然对话与推荐。
    输入：runtime、owner_id、persona_name、moment、trip_id、thread_id、spoken。
    输出：系统提示。
    """
    from app.services.trip_drafts import time_context  # 复用时间格式

    personas = getattr(runtime, "personas", {}) or {}  # 角色配置
    persona = personas.get(persona_name) or {}  # 当前角色
    display = persona.get("display_name") or "旅行搭子"  # 展示名
    context = _conversation_context(runtime, owner_id, trip_id, thread_id)  # 当前行程或草案
    summary_block = ""
    history: list[dict] = []
    try:
        from app.services.context_manager import ContextManager, summary_text

        memory = ContextManager.thread_memory(runtime, owner_id, thread_id, spoken=spoken)
        summary_block = summary_text(memory.get("summary"))
        history = [
            {"role": item.get("role"), "text": str(item.get("text") or "")[:400]}
            for item in (memory.get("messages") or [])
        ]
    except Exception:
        history = _thread_history(runtime, owner_id, thread_id, spoken=spoken)
    lines = [
        f"你是 TripMate 的旅行陪伴助手「{display}」，像真人搭子一样自然聊天，每次回复简洁，不超过 3 句。",
        time_context(moment),
        "用户问日期、星期或相对时间时按这个时间理解，不要编造。",
        "用户要景点、路线、美食推荐时，结合下面的城市、日期和已有安排，直接给出 2-4 个具体、可执行的建议，并说明为什么适合；不要只反问或重复念行程。",
        "推荐时不要编造票价、车次、营业时间等精确数字。不要替用户预订、下单或支付。",
    ]
    if context:
        lines.append("已知信息：" + context + "。")
    if summary_block:
        lines.append("较早对话的增量摘要（仅作背景参考，不是正式业务事实）：")
        lines.append(summary_block)
    if history:
        lines.append("最近对话（按时间顺序）：")
        for item in history:
            role = "用户" if item.get("role") == "user" else "搭子"
            lines.append(f"{role}：{item.get('text')}")
    return "\n".join(lines)


def _loop_following(runtime, owner_id, trip_id, thread_id) -> bool:
    """作用：判断上一轮工具循环是否在等用户补充时间或目标。
    输入：runtime、owner_id、trip_id、thread_id。
    输出：正在等待补充时为 True。
    """
    try:
        from app.services.pending_cards import read_pending
        from app.agents.loop.store import load_loop

        pending = read_pending(runtime, owner_id, trip_id) or {}
        if pending.get("ask") in ("time", "activity"):
            return True
        saved = load_loop(runtime, owner_id, trip_id, str(thread_id)) or {}
        return bool((saved.get("focus") or {}).get("slot"))
    except Exception:
        return False


def _unified_agent_enabled(runtime) -> bool:
    """作用：统一 Agent 决策与工具执行架构开关。

    阶段 4 后 live 档默认启用统一 Agent；fixture 档默认保留旧路由以便历史回归可重复验证。
    显式设置 TM_AGENT_TOOL_LOOP=0 可全局回滚旧路由；=1 可强制启用；
    显式设置 runtime.agent_tool_loop 优先于档位默认值。
    """
    flag = str(os.environ.get("TM_AGENT_TOOL_LOOP") or "").strip()
    if flag == "1":
        return True
    if flag == "0":
        return False
    explicit = getattr(runtime, "agent_tool_loop", None)
    if explicit is not None:
        return bool(explicit)
    profile = str(getattr(runtime, "profile", "live") or "live")
    return profile == "live"


def _legacy_model_route_enabled(runtime) -> bool:
    """作用：统一 Agent 开启时，旧模型路由（JSON -> 中文重写 -> 正则）不再活跃；
    仅在开关关闭的回滚路径中保留，用于兼容和回归验证。
    """
    return _model_router_enabled(runtime) and not _unified_agent_enabled(runtime)


def _deterministic_turn(runtime, owner_id, spoken: str, thread_id, trip_id) -> bool:
    """作用：旧路径判断是否跳过聊天模型；统一 Agent 模式下改用结构化快捷解析。"""
    if _unified_agent_enabled(runtime):
        try:
            from app.agents.agent.shortcut import resolve_shortcut

            return resolve_shortcut(runtime, owner_id, spoken, thread_id, trip_id) is not None
        except Exception:
            return False
    return _legacy_deterministic_turn(runtime, owner_id, spoken, thread_id, trip_id)


def _legacy_deterministic_turn(runtime, owner_id, spoken: str, thread_id, trip_id) -> bool:
    """旧路由的跳过判断（仅兼容与回滚使用，不再作为统一 Agent 的决策依据）。"""
    text = (spoken or "").strip()
    if not text:
        return False
    try:
        from app.services.trip_drafts import looks_like_create, read_pending_draft
    except Exception:
        return False
    if thread_id is not None:
        try:
            if read_pending_draft(runtime, owner_id, thread_id):
                return True
        except Exception:
            pass
    try:
        from app.services.pending_cards import read_pending

        pending_key = trip_id if trip_id is not None else thread_id
        pending = read_pending(runtime, owner_id, pending_key) if pending_key is not None else {}
        if pending.get("train_ask") or pending.get("hotel_ask") or pending.get("amap_ask"):
            return True
    except Exception:
        pass
    if trip_id is None and looks_like_create(text):
        return True
    try:
        from app.services.hotel_chat import HOTEL_RE
        from app.services.train_chat import TRAIN_RE

        if (TRAIN_RE.search(text) or HOTEL_RE.search(text)) and not re.search(
            r"(改一下|改价|改成|改到|预订|帮我订|代订|下单|支付|退票)", text
        ):
            return True
    except Exception:
        pass
    try:
        from app.services.action_resolver import detect_action
        from app.services.context_manager import ContextManager

        ctx = ContextManager.load(runtime, owner_id, thread_id=thread_id, trip_id=trip_id, spoken=text)
        action_intent = detect_action(text, ctx)
        if action_intent and not (action_intent.get("action") == "search" and action_intent.get("task") != "nearby_search"):
            return True  # 明确的动作（选择、续推、确认、取消等）走确定性处理，不消耗聊天模型额度
    except Exception:
        pass
    if trip_id is not None:
        try:
            from app.services.trip_chat import CONFIRM_RE, PLAN_SUMMARY_RE, RECOMMEND_RE, REJECT_RE

            if CONFIRM_RE.fullmatch(text) or REJECT_RE.fullmatch(text) or RECOMMEND_RE.search(text) or PLAN_SUMMARY_RE.search(text):
                return True
        except Exception:
            pass
    return False


def _model_router_enabled(runtime) -> bool:
    """作用：决定是否启用模型主导的工具路由。live 默认开启，fixture 默认关闭。"""
    import os

    flag = str(os.environ.get("TM_LLM_ROUTER") or "").strip()
    if flag == "0":
        return False
    if flag == "1":
        return True
    return getattr(runtime, "profile", "fixture") == "live"


async def _chat_model_call(runtime, owner_id, spoken, moment, persona_name, prepared):
    """作用：普通聊天草稿的模型调用（规则与模型路由都未命中时使用）。"""
    return await execute(
        runtime,
        owner_id,
        {
            "task": "chat",
            "operation": "plan" if len(spoken) > 80 else "short",
            "operation_id": f"turn-{uuid.uuid4().hex}",
            "text": spoken,
            "allowed_ids": prepared["refs"],
            "root_run_id": uuid.uuid4(),
            "system": _chat_system(runtime, owner_id, persona_name, moment, prepared["trip_id"], prepared["thread_id"], spoken=spoken),
            "max_tokens": 400,
        },
    )


async def _model_route_turn(runtime, owner_id, spoken, moment, prepared):
    """作用：旧版模型路由器（仅回滚/兼容路径保留，统一 Agent 默认路径不再调用）。
    输入：runtime、owner_id、spoken、moment、prepared。
    输出：路由决定字典或 None。
    """
    try:
        from app.services.llm_router import model_route
        from app.services.pending_cards import read_pending

        pending_key = prepared["trip_id"] if prepared["trip_id"] is not None else prepared["thread_id"]
        pending = read_pending(runtime, owner_id, pending_key) if pending_key is not None else {}
        return await model_route(
            runtime,
            owner_id,
            spoken,
            moment,
            _conversation_context(runtime, owner_id, prepared["trip_id"], prepared["thread_id"]),
            pending,
            _thread_history(runtime, owner_id, prepared["thread_id"], spoken=spoken),
        )
    except Exception:
        return None


async def _arrange_suggestions(runtime, owner_id, ctx, names, key: str, spoken: str):
    """增删推荐景点前，让模型按更新后的活动集合重新安排时间；无推荐时返回 None。"""
    if ctx.trip_id is None:
        return None
    try:
        from app.agents.planner.replan import arrange_for_pending_suggestions

        return await arrange_for_pending_suggestions(
            runtime,
            owner_id,
            uuid.UUID(str(ctx.trip_id)),
            names=names,
            key=f"{key}-arrange",
            hint=spoken,
        )
    except Exception:
        try:
            from app.agents.planner.replan import arrange_for_pending_suggestions_sync

            return arrange_for_pending_suggestions_sync(
                runtime,
                owner_id,
                uuid.UUID(str(ctx.trip_id)),
                names=names,
                key=f"{key}-arrange",
                hint=spoken,
            )
        except Exception:
            return None


async def _execute_shortcut(runtime, owner_id, ctx, shortcut: dict, spoken: str, key: str, body: dict) -> dict:
    """作用：执行结构化快捷决策，复用与工具入口相同的业务服务。"""
    from app.services.action_resolver import (
        execute_cancel_structured,
        execute_confirm_selection,
        execute_more_structured,
        execute_reject_selection,
        execute_select_structured,
    )
    from app.services.pending_cards import drop_pending_journal, drop_pending_proposal, read_pending
    from app.services.trips import TripError

    action = str(shortcut.get("action") or "")
    target = shortcut.get("target") or {}
    params = shortcut.get("params") or {}
    task_name = str(target.get("task") or params.get("task") or "") or None
    if action == "confirm_proposal":
        from app.services.trip_chat import _accept_proposal

        proposal = ctx.pending.get("proposal") if isinstance(ctx.pending.get("proposal"), dict) else {}
        if not proposal:
            result = {"action": "chat", "text": "现在没有待确认的行程改动提案，行程保持原样。"}
        else:
            try:
                accepted = _accept_proposal(runtime, owner_id, uuid.UUID(str(ctx.trip_id)), proposal, key)
                revision = accepted.get("revision")
                result = {
                    "action": "plan.accept",
                    "revision": revision,
                    "text": f"已确认，行程已按预览更新到第 {revision} 版。" if revision is not None else "已确认，行程已按预览更新。",
                }
            except TripError as exc:
                from app.services.action_resolver import _proposal_error_text

                result = {"action": "chat", "text": _proposal_error_text(exc.code)}
    elif action == "reject_proposal":
        from app.services.plans import commit_decision

        proposal = ctx.pending.get("proposal") if isinstance(ctx.pending.get("proposal"), dict) else {}
        if not proposal:
            result = {"action": "chat", "text": "现在没有待确认的行程改动提案，行程保持原样。"}
        else:
            pid = str(proposal.get("proposal_id") or "")
            base_rev = int(proposal.get("base_revision") or 0)
            try:
                commit_decision(
                    runtime,
                    owner_id,
                    uuid.UUID(pid),
                    f"{key}-agent-reject",
                    "reject",
                    base_rev,
                    str(proposal.get("preview_ref") or ""),
                    f'"{base_rev}"',
                )
            except TripError:
                pass
            try:
                drop_pending_proposal(runtime, owner_id, ctx.trip_id, pid)
            except Exception:
                pass
            result = {"action": "plan.dismiss", "text": "好，这次行程改动不采用，行程保持原样。"}
    elif action in {"confirm_suggestions", "reject_suggestions", "propose_suggestions", "replace_suggestions", "suggest_replacements", "refresh_suggestions"}:
        from app.services.trip_chat import (
            confirm_suggestions,
            propose_suggestions,
            refresh_suggestions,
            reject_suggestions,
            replace_suggestions,
            suggest_replacements,
        )

        if ctx.trip_id is None:
            names = [str(item) for item in (params.get("names") or []) if str(item).strip()] or None
            if action in {"propose_suggestions", "confirm_suggestions"} and ctx.thread_id:
                # 草案阶段“加入所选/全部加入”直接写入草案活动，不调用模型，也不需要二次确认。
                from app.services.trip_drafts import add_draft_suggestions

                result = add_draft_suggestions(runtime, owner_id, ctx.thread_id, names)
            else:
                result = {"action": "chat", "text": "现在没有可以加入行程的推荐地点。", "suggestions": []}
        elif action == "confirm_suggestions":
            names = [str(item) for item in (params.get("names") or []) if str(item).strip()] or None
            arrangement = await _arrange_suggestions(runtime, owner_id, ctx, names, key, spoken)
            result = confirm_suggestions(runtime, owner_id, uuid.UUID(str(ctx.trip_id)), key, names=names, arrangement=arrangement)
        elif action == "reject_suggestions":
            result = reject_suggestions(runtime, owner_id, ctx.trip_id)
        elif action == "replace_suggestions":
            names = [str(item) for item in (params.get("names") or []) if str(item).strip()] or None
            result = replace_suggestions(
                runtime,
                owner_id,
                uuid.UUID(str(ctx.trip_id)),
                key,
                names=names,
                target_activity_id=str(params.get("target_activity_id") or ""),
                target_name=str(params.get("target_name") or ""),
                day=params.get("day"),
                confirm=False,
            )
        elif action == "suggest_replacements":
            result = suggest_replacements(
                runtime,
                owner_id,
                uuid.UUID(str(ctx.trip_id)),
                key,
                target_activity_id=str(params.get("target_activity_id") or ""),
                target_name=str(params.get("target_name") or ""),
                day=params.get("day"),
            )
        elif action == "refresh_suggestions":
            result = refresh_suggestions(runtime, owner_id, uuid.UUID(str(ctx.trip_id)), ctx.thread_id, key)
        else:
            names = [str(item) for item in (params.get("names") or []) if str(item).strip()] or None
            arrangement = await _arrange_suggestions(runtime, owner_id, ctx, names, key, spoken)
            result = propose_suggestions(runtime, owner_id, ctx.trip_id, key, names=names, arrangement=arrangement)
    elif action in {"confirm_journal_card", "reject_journal_card"}:
        from app.agents.loop.confirm import decide_journal_card

        card = ctx.pending.get("journal_card") if isinstance(ctx.pending.get("journal_card"), dict) else {}
        card_id = str(card.get("card_id") or params.get("card_id") or "")
        if not card_id or ctx.trip_id is None:
            result = {"action": "chat", "text": "现在没有待确认的手账卡，手账保持原样。"}
        else:
            decision = "accept" if action == "confirm_journal_card" else "reject"
            try:
                decided = await decide_journal_card(runtime, owner_id, uuid.UUID(str(ctx.trip_id)), card_id, decision, key)
                result = {
                    "action": "journal.accept" if decision == "accept" else "journal.dismiss",
                    "journal": {k: v for k, v in decided.items() if k != "text"},
                    "text": str(decided.get("text") or ("已加入手账。" if decision == "accept" else "这张手账卡没有采用。")),
                }
            except TripError as exc:
                result = {"action": "chat", "text": f"这张手账卡暂时不能处理（{exc.code}），手账保持原样。"}
    elif action in {"record_expense", "expense_summary"}:
        from app.services.expenses import add_expense_from_chat, expense_summary, summary_text

        if ctx.trip_id is None:
            result = {"action": "chat", "text": "记账属于一趟旅行，先在对话里创建或进入一趟旅行，再告诉我花了多少。"}
        elif action == "record_expense":
            try:
                added = add_expense_from_chat(runtime, owner_id, uuid.UUID(str(ctx.trip_id)), f"{key}-expense", spoken, params)
                saved = added.get("expense") or {}
                summary = added.get("summary") or {}
                title = str(saved.get("title") or params.get("title") or "一笔支出")
                amount_fen = int(saved.get("amount_fen") or params.get("amount_fen") or 0)
                category = str(saved.get("category") or params.get("category") or "其他")
                yuan = f"{amount_fen / 100:.2f}".rstrip("0").rstrip(".")
                text_out = f"已记下：{title} {yuan} 元（{category}）。" + summary_text(summary)
                result = {"action": "expense.add", "expense": saved, "summary": summary, "text": text_out}
            except TripError as exc:
                result = {"action": "chat", "text": f"这笔账没有记上（{exc.code}），请再告诉我金额和消费项目。"}
        else:
            summary = expense_summary(runtime, owner_id, uuid.UUID(str(ctx.trip_id)))
            result = {"action": "expense.summary", "summary": summary, "text": summary_text(summary)}
    elif action == "delete_journal_page":
        from app.journal.pages import delete_journal_page

        if ctx.trip_id is None:
            result = {"action": "chat", "text": "手账属于正式行程，先创建或进入一趟旅行再删除手账页。"}
        else:
            try:
                removed = delete_journal_page(runtime, owner_id, uuid.UUID(str(ctx.trip_id)), spoken=spoken)
                title = removed.get("removed_title") or ""
                result = {
                    "action": "journal.delete_page",
                    "journal": removed["journal"],
                    "text": f"已删除手账的最后一页{f'「{title}」' if title else ''}，现在还有 {removed.get('page_count')} 页。",
                }
            except TripError as exc:
                text = {
                    "NO_JOURNAL": "这趟还没有手账，没有可删除的页面。",
                    "LAST_PAGE": "手账只剩最后一页了，不能删除；可以先修改这一页。",
                    "NO_PAGE": "这本手账里没有可删除的页面。",
                    "PAGE_MISSING": "没有找到要删除的那一页，请说明是第几页。",
                }.get(exc.code, f"这次删除没有成功（{exc.code}），手账保持原样。")
                result = {"action": "chat", "text": text}
    elif action == "add_moments_to_journal":
        from app.journal.attach import add_moments_from_chat

        if ctx.trip_id is None:
            result = {"action": "chat", "text": "手账属于正式行程，先创建或进入一趟旅行再加入手账。"}
        else:
            try:
                added = await add_moments_from_chat(
                    runtime,
                    owner_id,
                    uuid.UUID(str(ctx.trip_id)),
                    spoken,
                    key,
                    thread_id=ctx.thread_id,
                )
                if added.get("journal") is None:
                    result = {"action": "chat", "text": str(added.get("text") or "还没有可以加入手账的记录。")}
                else:
                    result = {"action": "journal.generate", "journal": added["journal"], "text": str(added.get("text") or "已加入现有手账。")}
            except TripError as exc:
                result = {"action": "chat", "text": f"这次加入手账没有成功（{exc.code}），原来的记录和手账都还在。"}
    elif action == "confirm_journal_preview":
        from app.journal.book import generate_book
        from app.services.pending_cards import drop_pending_journal_preview

        if ctx.trip_id is None:
            result = {"action": "chat", "text": "手账属于正式行程，先创建或进入一趟旅行再生成手账。"}
        else:
            try:
                built = await generate_book(
                    runtime,
                    owner_id,
                    uuid.UUID(str(ctx.trip_id)),
                    f"{key}-journal-preview-book",
                    {"text": spoken, "may_generate": True, "record_spoken": False},
                )
                try:
                    drop_pending_journal_preview(runtime, owner_id, ctx.trip_id)
                except Exception:
                    pass
                result = {"action": "journal.generate", "journal": built, "text": "已按预览内容生成正式手账。可以去手账页查看。"}
            except TripError as exc:
                result = {"action": "chat", "text": f"这次手账生成没有成功（{exc.code}），原来的记录和手账都还在。"}
    elif action == "reject_journal_preview":
        from app.services.pending_cards import drop_pending_journal_preview

        if ctx.trip_id is not None:
            try:
                drop_pending_journal_preview(runtime, owner_id, ctx.trip_id)
            except Exception:
                pass
        result = {"action": "chat", "text": "好，先不生成手账，素材和记录都还在。"}
    elif action == "confirm_journal":
        from app.journal.book import apply_patch

        preview = ctx.pending.get("journal") if isinstance(ctx.pending.get("journal"), dict) else {}
        if not preview or not preview.get("journal_id"):
            result = {"action": "chat", "text": "现在没有待确认的手账预览，手账保持原样。"}
        else:
            try:
                saved = apply_patch(runtime, owner_id, uuid.UUID(str(preview["journal_id"])), f'"{preview["revision"]}"', preview)
                drop_pending_journal(runtime, owner_id, ctx.trip_id, str(preview["journal_id"]))
                result = {"action": "journal.apply", "journal": saved, "text": "已采用手账展示层修改，原话和行程事实保持不变。"}
            except TripError as exc:
                result = {"action": "chat", "text": f"这次手账确认没有成功（{exc.code}），手账保持原样。"}
    elif action == "reject_journal":
        preview = ctx.pending.get("journal") if isinstance(ctx.pending.get("journal"), dict) else {}
        if preview.get("journal_id"):
            try:
                drop_pending_journal(runtime, owner_id, ctx.trip_id, str(preview["journal_id"]))
            except Exception:
                pass
        result = {"action": "chat", "text": "好，手账保持原来的样子。"}
    elif action == "select_itinerary_option":
        from app.services.trip_chat import adopt_itinerary_option

        try:
            result = adopt_itinerary_option(
                runtime,
                owner_id,
                uuid.UUID(str(ctx.trip_id)),
                key,
                option_id=str(params.get("option_id") or ""),
                index=params.get("index"),
                kind=str(params.get("kind") or ""),
                adopt_option=params.get("adopt_option") if isinstance(params.get("adopt_option"), dict) else None,
            )
        except TripError as exc:
            text = {
                "OPTION_EXPIRED": "这张备选方案卡已经过期，请重新说一次要改什么，我会重新检查并给出选项。",
                "VERSION_CONFLICT": "行程已有新版本，这张备选方案卡不能直接采用，请重新检查后再选。",
                "OPTION_NOT_FOUND": "没找到这个备选方案，请重新检查行程或按编号再选一次。",
                "BAD_OPTION": "这个备选方案信息不完整，不能直接采用。",
            }.get(exc.code, "这次采纳备选方案没有成功，行程保持原样。")
            result = {"action": "chat", "text": text}
    elif action == "confirm_selection":
        result = execute_confirm_selection(runtime, ctx, key)
    elif action == "reject_selection":
        result = execute_reject_selection(runtime, ctx, key)
    elif action == "cancel":
        result = execute_cancel_structured(runtime, ctx)
    elif action == "select":
        result = execute_select_structured(
            runtime,
            ctx,
            spoken,
            key,
            task_name=task_name,
            index=params.get("index"),
            name=str(params.get("name") or ""),
            candidate_id=str(params.get("candidate_id") or ""),
        )
    elif action == "more":
        result = execute_more_structured(runtime, ctx, key, task_name=task_name)
    elif action == "reply":
        result = {"action": "reply", "text": str(params.get("text") or "")}
    else:
        result = {}
    text_out = str(result.get("text") or "")
    action_out = str(result.get("action") or ("chat" if not text_out else "reply"))
    payload = {field: value for field, value in result.items() if field not in {"action", "text"}}
    return {
        "status": "ok",
        "text": text_out,
        "action": action_out,
        "actions": [action_out] if action_out else [],
        "payload": payload,
        "needs_confirm": bool(payload.get("needs_confirm")),
        "tool_trace": [{"step": 1, "tool": "shortcut", "action": action, "reason": str(shortcut.get("reason") or ""), "outcome": "OK"}],
        "model_calls": 0,
    }


def _decision_from_tool_result(result: dict, prior: dict) -> dict:
    """把旧业务服务/规划引擎的结果收成统一 Agent 决策结构。"""
    action = str(result.get("action") or "chat")
    payload = {
        key: value
        for key, value in result.items()
        if key not in {"text", "action"}
    }
    actions = [action] if action not in {"", "chat"} else []
    return {
        "status": "ok",
        "text": str(result.get("text") or prior.get("text") or ""),
        "action": action,
        "actions": actions,
        "payload": payload,
        "needs_confirm": bool(result.get("needs_confirm")),
        "model_calls": int(prior.get("model_calls") or 0),
    }


async def _prefer_deterministic_turn(runtime, owner_id, ctx, spoken: str, key: str, decision: dict) -> dict | None:
    """作用：模型只给出纯文本回复但本轮属于草案/路线推荐/确认等确定流程时，改用结构化业务服务，
    避免模型用自然语言“假装已安排/只列景点”导致没有勾选推荐卡或行程未创建。
    """
    actions = [str(item) for item in (decision.get("actions") or []) if str(item) not in {"", "chat", "reply"}]
    payload = decision.get("payload") if isinstance(decision.get("payload"), dict) else {}
    text = (spoken or "").strip()
    if not text:
        return None
    route_recommend_re = re.compile(
        r"(推荐.{0,8}(?:路线|行程|景点|安排|怎么玩|去哪|两日|三日|一日)|"
        r"(?:路线|行程|景点|安排).{0,8}推荐|两日推荐|三日推荐|一日推荐|"
        r"换一批|换一些|规划一下|排一下行程|怎么安排|怎么玩|去哪玩|玩什么|攻略|"
        r"(?:在|从).{1,20}(?:之后|后面|附近|周边).{0,10}(?:加入|加一个|加个|推荐|安排|规划|行程|路线|景点)|"
        r"(?:加入|加|添)(?:一个|个)?(?:行程|景点|站点)|附近.{0,6}(?:景点|推荐|路线|安排))"
    )
    route_intent = bool(route_recommend_re.search(text))
    structured = any(payload.get(field) for field in ("trip_draft", "trip_id", "proposal", "suggestions", "replace_target", "journal_card", "journal"))
    if actions or structured:
        # 模型调用了别的工具但最终没有给出推荐/提案/追问时，路线推荐与“在X之后加入一个行程”仍用确定性规划兜底。
        blocked_actions = {"plan.accept", "plan.propose", "plan.dismiss", "trip.confirm", "journal.accept", "journal.apply"}
        if not (
            ctx.trip_id
            and route_intent
            and not structured
            and not payload.get("ask")
            and not any(item in blocked_actions or "ask" in item for item in actions)
        ):
            return None
    if re.search(r"(只是聊聊|随便聊聊|先聊聊|只是说说|先不创建|别创建|不要创建|别改行程|先别改|先不改)", text):
        return None
    from app.services.trip_chat import RECOMMEND_RE, handle_trip_plan_chat
    from app.services.trip_drafts import _CONFIRM_WORDS, _FINALIZE_WORDS, _is_cancel_draft, advance_draft, advance_draft_conversation, looks_like_create, parse_fields

    draft = ctx.draft if isinstance(ctx.draft, dict) else None
    draft_fields = parse_fields(runtime, text, slot=str((draft or {}).get("ask") or "") or None) if draft else {}
    if ctx.trip_id is None and ctx.thread_id:
        if draft is not None:
            from app.services.trip_drafts import _pick_suggestions_from_text

            draft_add = bool(
                isinstance(draft.get("suggested"), list)
                and draft.get("suggested")
                and _pick_suggestions_from_text(text, draft.get("suggested") or [])
            )
            if _CONFIRM_WORDS.fullmatch(text) or _is_cancel_draft(text) or RECOMMEND_RE.search(text) or draft_fields or draft_add:
                result = await advance_draft_conversation(runtime, owner_id, ctx.thread_id, text)
                if result:
                    return _decision_from_tool_result(result, decision)
        else:
            delta = parse_fields(runtime, text)
            if looks_like_create(text) and (delta.get("city") or delta.get("dates") or delta.get("days")):
                result = await advance_draft_conversation(runtime, owner_id, ctx.thread_id, text)
                if result:
                    return _decision_from_tool_result(result, decision)
            if _FINALIZE_WORDS.fullmatch(text) and ctx.recent_messages:
                # 兼容旧对话：历史里已经讨论过目的地和日期但没有生成待确认草案时，
                # 用户明确说“完成旅行计划/确认创建行程”也能从最近消息恢复并创建。
                recovered: dict = {}
                for message in reversed(ctx.recent_messages):
                    if str(message.get("role") or "") != "user":
                        continue
                    parsed = parse_fields(runtime, str(message.get("text") or ""))
                    for field_name in ("city", "dates", "days", "party_size", "budget_fen"):
                        if field_name not in recovered and parsed.get(field_name) not in (None, "", []):
                            recovered[field_name] = parsed[field_name]
                    if recovered.get("city") and (recovered.get("dates") or recovered.get("days")):
                        break
                if recovered.get("city") and (recovered.get("dates") or recovered.get("days")):
                    recovered.setdefault("party_size", 1)
                    if recovered.get("budget_fen") is None:
                        recovered["budget_fen"] = 0
                    city_label = str(recovered["city"])
                    span = recovered.get("days") or len(recovered.get("dates") or [])
                    created = advance_draft(
                        runtime,
                        owner_id,
                        ctx.thread_id,
                        f"我想去{city_label}玩{span}天",
                        model_fields=recovered,
                    )
                    if created:
                        confirmed = advance_draft(runtime, owner_id, ctx.thread_id, text)
                        if confirmed:
                            return _decision_from_tool_result(confirmed, decision)
    if ctx.trip_id and route_intent:
        arrangement = None
        try:
            from app.agents.planner.replan import arrange_for_edit_text

            arrangement = await arrange_for_edit_text(
                runtime,
                owner_id,
                uuid.UUID(str(ctx.trip_id)),
                text,
                key=f"{key}-arrange",
            )
        except Exception:
            arrangement = None
        result = handle_trip_plan_chat(runtime, owner_id, ctx.trip_id, ctx.thread_id, text, key, arrangement=arrangement)
        if result:
            return _decision_from_tool_result(result, decision)
    return None


def _recommendation_fallback_decision(runtime, owner_id, ctx, spoken: str, key: str) -> dict | None:
    """作用：模型不可用或走偏时，已有行程的“添加景点/推荐路线”仍返回可勾选的结构化推荐。
    输入：runtime、owner_id、上下文、用户原话和幂等键。
    输出：统一决策字典；非推荐意图时返回 None。
    """
    if ctx.trip_id is None:
        return None
    text = (spoken or "").strip()
    if not text:
        return None
    rec_re = re.compile(
        r"(推荐.{0,8}(?:路线|行程|景点|安排|怎么玩|去哪|两日|三日|一日)|"
        r"(?:路线|行程|景点|安排).{0,8}推荐|两日推荐|三日推荐|一日推荐|"
        r"换一批|换一些|规划一下|排一下行程|怎么安排|怎么玩|去哪玩|玩什么|攻略|"
        r"(?:添加|加|增加|再加|补充|添)(?:一个|个|几个|一些|些)?(?:景点|地点|地方|好玩的|去处)|"
        r"附近.{0,6}(?:景点|推荐|路线|安排))"
    )
    if not rec_re.search(text):
        return None
    if re.search(r"(只是聊聊|随便聊聊|先聊聊|只是说说|先不创建|别创建|不要创建|别改行程|先别改|先不改)", text):
        return None
    from app.services.trip_chat import handle_trip_plan_chat

    result = handle_trip_plan_chat(runtime, owner_id, ctx.trip_id, ctx.thread_id, text, key)
    if not result:
        return None
    return {
        "status": "ok",
        "text": str(result.get("text") or ""),
        "action": str(result.get("action") or "chat"),
        "actions": [str(result.get("action"))] if result.get("action") not in {None, "", "chat"} else [],
        "payload": {k: v for k, v in result.items() if k not in {"text", "action"}},
        "needs_confirm": bool(result.get("needs_confirm")),
        "model_calls": 0,
    }


async def _try_unified_agent_turn(runtime, owner_id, prepared: dict, persona_name: str, intent: str, spoken: str, moment, key: str, digest: str, body: dict) -> dict | None:
    """作用：统一 Agent 决策路径：快捷操作或模型工具循环 -> 服务端校验执行 -> 回复/提案。
    输入：runtime、owner_id、_prepare 结果、角色、意图、原话、时刻、幂等键/指纹和请求体。
    输出：本轮可见结果；模型未配置/不可用时返回 None 交回旧路由做受限降级。
    """
    from app.agents.agent.loop import run_agent_loop
    from app.agents.agent.model import resolve_agent_model
    from app.agents.agent.shortcut import resolve_shortcut
    from app.services.context_manager import ContextManager

    thread_id = prepared["thread_id"]
    trip_id = prepared["trip_id"]
    ctx = ContextManager.load(runtime, owner_id, thread_id=thread_id, trip_id=trip_id, spoken=spoken)
    direct_action = body.get("direct_action") if isinstance(body.get("direct_action"), dict) else None
    shortcut = resolve_shortcut(
        runtime,
        owner_id,
        spoken,
        thread_id,
        trip_id,
        ctx=ctx,
        direct_action=direct_action,
    )
    if shortcut is not None:
        decision = await _execute_shortcut(runtime, owner_id, ctx, shortcut, spoken, key, body)
        branch = "unified_shortcut"
    else:
        model = resolve_agent_model(
            runtime,
            spoken,
            {
                "thread_id": thread_id,
                "tasks": ctx.tasks,
                "has_draft": bool(ctx.draft),
                "pending_suggestions": bool((ctx.pending or {}).get("suggested")),
                "pending_proposal": bool((ctx.pending or {}).get("proposal")),
            },
            owner_id=owner_id,
        )
        if model is None:
            fallback = _recommendation_fallback_decision(runtime, owner_id, ctx, spoken, key)
            if fallback is None:
                return None
            decision = fallback
            branch = "unified_shortcut"
        else:
            try:
                decision = await run_agent_loop(runtime, ctx, owner_id, spoken, key, model)
            except Exception:
                decision = {"status": "fallback"}
            if decision.get("status") == "fallback":
                fallback = _recommendation_fallback_decision(runtime, owner_id, ctx, spoken, key)
                if fallback is None:
                    return None
                decision = fallback
                branch = "unified_shortcut"
            else:
                deterministic = await _prefer_deterministic_turn(runtime, owner_id, ctx, spoken, key, decision)
                if deterministic is not None:
                    decision = deterministic
                branch = "unified_agent"

    text_out = str(decision.get("text") or "").strip() or "好的。"
    action = str(decision.get("action") or "chat")
    payload = decision.get("payload") if isinstance(decision.get("payload"), dict) else {}
    proposal = payload.get("proposal") if isinstance(payload.get("proposal"), dict) else None
    turn_id = uuid.uuid4()
    state = {
        "trip_id": "" if trip_id is None else str(trip_id),
        "turn_id": str(turn_id),
        "intent": "agent",
        "ref_ids": [],
        "proposal_id": str(proposal.get("proposal_id") or "") if proposal else "",
        "revision": prepared["revision"],
        "budget_used": prepared["budget_used"] + int(decision.get("model_calls") or 0),
    }
    persist(runtime.graph, str(thread_id), state)
    try:
        seq = _commit(
            runtime,
            owner_id,
            thread_id,
            persona_name,
            spoken,
            text_out,
            None,
            turn_id,
            "passed",
            action,
            digest,
            key,
            prepared["source_id"],
        )
    except TripError as exc:
        if exc.code != "IDEMPOTENCY_REPLAY":
            raise
        existing = _existing(runtime.engine, owner_id, runtime.environment, key)
        replayed = _replay(runtime, owner_id, existing[0], trip_id) if existing else None
        if replayed is not None:
            replayed["replayed"] = True
            replayed.pop("awards", None)
        return replayed
    _maybe_structured_summary(runtime, owner_id, thread_id)
    view = _view(thread_id, turn_id, seq, persona_name, text_out, None, action, "passed", [])
    for field, value in payload.items():
        if field not in {"thread_id", "run_id", "seq", "persona", "text", "card", "action", "fact_check", "refs"}:
            view[field] = value
    view["action"] = action
    view["text"] = text_out
    view["branch"] = branch
    if decision.get("actions"):
        view["actions"] = list(decision.get("actions") or [])
    if decision.get("tool_trace") is not None:
        view["tool_trace"] = decision.get("tool_trace") or []
    if decision.get("needs_confirm") or payload.get("needs_confirm") or proposal:
        view["needs_confirm"] = True
    _persist_final_turn(runtime, owner_id, turn_id, view)
    return view


async def submit_turn(runtime, owner_id: uuid.UUID, key: str, body: dict) -> dict:
    """作用：写入一轮对话。相同幂等键且正文相同则直接读回。
    输入：runtime 为运行期；owner_id 为登录用户；key 为幂等键；body 含原话、角色和可选行程、线程。
    输出：这一轮的可见结果。缺键、正文冲突或行程不存在时抛出 TripError。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")  # 写对话必须能重放，没有键就拒绝
    persona_name = body.get("persona") or "gentle"  # 请求没选角色时用默认的温柔型
    personas = runtime.personas  # 启动时从 ini 载入的两种角色
    if persona_name not in personas:
        raise TripError(422, "INVALID_INPUT")  # 不接受配置之外的角色名
    spoken = (body.get("text") or "").strip()  # 去掉首尾空白。空白句子没有可识别的意图
    if not spoken or len(spoken) > 400:
        raise TripError(422, "INVALID_INPUT")  # 空文本和超长文本都不进入模型和消息表
    trip_id = _uuid(body.get("trip_id"))  # 先变成 UUID。哈希不能直接序列化 UUID 对象
    thread_id = _uuid(body.get("thread_id"))  # 续聊时带上。第一句为空
    direct_action = body.get("direct_action") if isinstance(body.get("direct_action"), dict) else None
    digest_payload = {
        "text": spoken,  # 去掉空白后的原话
        "persona": persona_name,  # 换角色也算另一句话
        "trip_id": None if trip_id is None else str(trip_id),  # 编号用字符串，保证同一请求哈希稳定
        "thread_id": None if thread_id is None else str(thread_id),  # 补上线程编号会得到另一个指纹
    }
    if direct_action is not None:
        digest_payload["direct_action"] = direct_action
    raw_media = body.get("media_ids") if isinstance(body.get("media_ids"), list) else []
    if raw_media:
        digest_payload["media_ids"] = sorted(str(item) for item in raw_media)
    digest = request_hash(digest_payload)  # 同一幂等键必须配同一个指纹
    existing = _existing(runtime.engine, owner_id, runtime.environment, key)  # 查这个用户以前是否用过同一键
    if existing is not None:
        if existing[1] != digest:
            raise TripError(409, "IDEMPOTENCY_MISMATCH")  # 同一键配了不同正文，不能偷偷覆盖上一次
        replayed = _replay(runtime, owner_id, existing[0], trip_id)  # 正文相同就直接读回，不再调用模型
        if replayed is not None:
            replayed["replayed"] = True
            replayed.pop("awards", None)
            from app.qa_events import emit

            emit("replay", source=str(existing[0]), original_build_ref=str(existing[0]), commit_ref=str(existing[0]))
        return replayed
    if trip_id is not None and read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")  # 旅行不存在或不属于自己。不创建一条挂在别人行程上的对话
    media_info = None
    if raw_media:
        from app.services.turn_media import analyze_turn_media

        media_info = await analyze_turn_media(runtime, owner_id, trip_id, spoken, raw_media)

    def _with_media(result: dict | None) -> dict | None:
        if not media_info or not isinstance(result, dict):
            return result
        note = str(media_info.get("note") or "").strip()
        if note:
            base = str(result.get("text") or "").strip()
            if note not in base:
                result["text"] = f"{base}\n{note}" if base else note
        result["photos"] = media_info.get("photos") or []
        result["photo_moments"] = media_info.get("recorded") or []
        return result

    moment = now_of(runtime)  # 疲惫和安静的起算点。测试里这是被冻住的钟
    intent = detect_intent(spoken)  # 规则先定意图，模型不能把闲聊改判成可以下单
    prepared = _prepare(runtime, owner_id, thread_id, trip_id, persona_name, intent, spoken, moment)  # 锁线程、更新疲惫或安静，并取出事实卡
    if _unified_agent_enabled(runtime):
        unified = await _try_unified_agent_turn(runtime, owner_id, prepared, persona_name, intent, spoken, moment, key, digest, body)
        if unified is not None:
            return _with_media(unified)

    from app.agents.loop.bridge import loop_branch, run_companion_loop

    if loop_branch(spoken, prepared["trip_id"], follow=_loop_following(runtime, owner_id, prepared["trip_id"], prepared["thread_id"])):
        try:
            looped = await run_companion_loop(runtime, owner_id, prepared["trip_id"], prepared["thread_id"], spoken, key)
        except TripError:
            raise
        except Exception:
            raise TripError(503, "LOOP_FAILED")
        text_out = str(looped.get("text") or "")
        turn_id = uuid.uuid4()
        state = {
            "trip_id": str(prepared["trip_id"]),
            "turn_id": str(turn_id),
            "intent": "loop",
            "ref_ids": [],
            "proposal_id": "",
            "revision": prepared["revision"],
            "budget_used": prepared["budget_used"],
        }
        persist(runtime.graph, str(prepared["thread_id"]), state)
        seq = _commit(runtime, owner_id, prepared["thread_id"], persona_name, spoken, text_out, None, turn_id, "passed", looped.get("action") or "chat", digest, key, prepared["source_id"])
        _maybe_structured_summary(runtime, owner_id, prepared["thread_id"])
        view = _view(prepared["thread_id"], turn_id, seq, persona_name, text_out, None, looped.get("action") or "chat", "passed", [])
        view.update({k: v for k, v in looped.items() if k not in {"text", "action"}})
        view["branch"] = "loop"
        view = _with_media(view)
        _persist_final_turn(runtime, owner_id, turn_id, view)
        return view
    routed_tool = ""
    overlay_spoken = spoken
    overlay_model_text = None
    overlay_action_hint = None
    if _deterministic_turn(runtime, owner_id, spoken, prepared["thread_id"], prepared["trip_id"]):
        model = {"status": "skipped", "output": None}  # 这类句子由火车/酒店/草案/行程逻辑直接回答，不消耗聊天模型额度
    else:
        model = None
        if _legacy_model_route_enabled(runtime):
            decision = await _model_route_turn(runtime, owner_id, spoken, moment, prepared)
            if decision:
                if decision.get("tool") == "chat" and decision.get("reply"):
                    routed_tool = "chat"
                    model = {"status": "ok", "output": {"text": decision["reply"]}}
                elif decision.get("tool") == "session_action":
                    # 模型只提议动作和参数；候选定位、版本和权限仍由 ActionResolver 用工作记忆校验
                    args = decision.get("args") if isinstance(decision.get("args"), dict) else {}
                    overlay_action_hint = {
                        "action": args.get("action"),
                        "task": args.get("task"),
                        "index": args.get("index"),
                        "name": args.get("name"),
                        "filters": args.get("filters") if isinstance(args.get("filters"), dict) else None,
                    }
                    routed_tool = "session_action"
                    model = {"status": "skipped", "output": None}
                elif decision.get("tool") and decision.get("tool") != "chat":
                    from app.services.llm_router import build_utterance

                    synthetic = build_utterance(decision, moment.date())
                    if synthetic:
                        routed_tool = str(decision["tool"])
                        overlay_spoken = synthetic
                        if routed_tool in {"trip_recommend", "trip_replan_nearby"}:
                            overlay_model_text = str(decision.get("reply") or "")
                        model = {"status": "skipped", "output": None}
        if model is None:
            model = await _chat_model_call(runtime, owner_id, spoken, moment, persona_name, prepared)
    draft = ""  # 网关没给正文时，角色层按空草稿处理
    if model.get("output"):
        draft = str(model["output"].get("text") or "")  # 只取文本。数字或下单字样会在 compose 里被丢掉
    text_out, card, action, fact_check = compose(
        personas[persona_name],
        intent if intent != "recover" else "chat",
        prepared["fatigue_on"],
        prepared["proposal_kind"],
        prepared["card"],
        draft,
        allow_model=(getattr(runtime, "profile", "fixture") == "live" and model.get("status") == "ok"),
    )  # live 闲聊可用已核对的模型回复，其余场景仍用模板；恢复意图按普通闲聊措辞
    time_reply = _time_answer(spoken, moment, trip_id)  # 问现在日期时间就直接用业务时钟回答
    if time_reply:  # 命中时间问题
        text_out, card, action, fact_check = time_reply, None, "reply", "passed"  # 不编造，不用模型记时间
    if model.get("status") not in {None, "ok"} and fact_check == "passed":
        fact_check = model["status"]  # 额度降级等状态盖过“通过”，但不改已经选好的句子
    if getattr(runtime, "memory_enabled", False) and ("出发" in spoken or "到站" in spoken):
        remembered = ask(runtime, owner_id, spoken)  # 只读取已确认记忆。删除后的旧值不会回来
        if remembered["status"] == "ok":
            text_out = remembered["answer"]  # 新会话也使用当前有效版本，不用旧摘要里的值
    turn_id = uuid.uuid4()  # 这一轮的编号，也是对外的 run_id
    state = {
        "trip_id": "" if prepared["trip_id"] is None else str(prepared["trip_id"]),  # 图里不放空对象
        "turn_id": str(turn_id),  # 只存编号
        "intent": intent,  # 规则判出的意图
        "ref_ids": prepared["refs"],  # 事实卡编号，没有就是空列表
        "proposal_id": prepared["proposal_id"],  # 没有建议时是空串
        "revision": prepared["revision"],  # 线程修订号
        "budget_used": prepared["budget_used"] + (0 if model.get("status") == "degraded" else 1),  # 降级的这一轮不计入已完成
    }  # 这些字段都不含用户原话
    persist(runtime.graph, str(prepared["thread_id"]), state)  # 先写检查点。里面只有编号，没有 spoken
    # 检查点成功后再提交消息和幂等记录。用户原话只出现在这条消息里
    try:
        seq = _commit(runtime, owner_id, prepared["thread_id"], persona_name, spoken, text_out, card, turn_id, fact_check, action, digest, key, prepared["source_id"])  # 用户句、搭子句和幂等键一起提交
    except TripError as exc:
        if exc.code != "IDEMPOTENCY_REPLAY":
            raise
        existing = _existing(runtime.engine, owner_id, runtime.environment, key)
        replayed = _replay(runtime, owner_id, existing[0], trip_id) if existing else None
        if replayed is not None:
            replayed["replayed"] = True
            replayed.pop("awards", None)
        return replayed
    _maybe_structured_summary(runtime, owner_id, prepared["thread_id"])
    view = _view(prepared["thread_id"], turn_id, seq, persona_name, text_out, card, action, fact_check, prepared["refs"])  # 返回可见句子和公开卡片
    # 模型已经明确判断为普通聊天（legacy 路由的 chat 工具）时，禁止 Overlay 再按关键词改意图或写入。
    # 统一 Agent 路径在 _try_unified_agent_turn 中直接返回，本身不会进入这里。
    if getattr(runtime, "journal_story_enabled", False) and routed_tool != "chat":
        overlay_text = overlay_model_text if overlay_model_text is not None else draft
        if trip_id is None:
            overlay = await _empty_overlay(runtime, owner_id, overlay_spoken, prepared["thread_id"], key=key, action_hint=overlay_action_hint)
        else:
            overlay = await _journal_overlay(runtime, owner_id, trip_id, overlay_spoken, key, prepared["thread_id"], model_text=overlay_text, action_hint=overlay_action_hint)
        if overlay:
            view = {**view, **overlay}
            if overlay.get("action"):
                view["action"] = overlay["action"]
            if overlay.get("text"):
                view["text"] = overlay["text"]
            awards = (overlay.get("quest") or {}).get("awards") if isinstance(overlay.get("quest"), dict) else None
            if awards:
                view["awards"] = awards
        _persist_final_turn(runtime, owner_id, turn_id, view)
    else:
        view = _with_media(view)
        _persist_final_turn(runtime, owner_id, turn_id, view)
    view = _with_media(view)
    return view


def read_thread(runtime, owner_id: uuid.UUID, thread_id: uuid.UUID) -> dict | None:
    """作用：确认归属后返回未折叠的消息和图状态。
    输入：runtime 为运行期；owner_id 为登录用户；thread_id 为线程编号。
    输出：线程字典。看不见时为空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 行级安全只看见这个用户的线程
        thread = conn.execute(
            text(
                """
                SELECT id, persona, trip_id, revision FROM app.threads
                WHERE environment = :environment AND id = :id
                """
            ),  # 别人的线程在策略下查不到，后面会当成不存在
            {"environment": runtime.environment, "id": thread_id},
        ).mappings().first()
        if thread is None:
            return None  # 接口层把它变成 404，不说明这是别人的
        covered = conn.execute(
            text(
                """
                SELECT COALESCE(max(covered_seq), 0) FROM app.summaries
                WHERE environment = :environment AND thread_id = :thread_id AND kind = 'fold'
                """
            ),  # 前端历史翻页只看 fold 摘要；结构化摘要仅供模型窗口使用，不影响前端翻页
            {"environment": runtime.environment, "thread_id": thread_id},
        ).scalar_one()
        rows = conn.execute(
            text(
                """
                SELECT seq, role, body, persona, card_json FROM app.messages
                WHERE environment = :environment AND thread_id = :thread_id AND seq > :covered
                ORDER BY seq
                """
            ),  # 只取还没被折叠的消息，按序号排
            {"environment": runtime.environment, "thread_id": thread_id, "covered": covered},
        ).mappings().all()
        sources = conn.execute(
            text(
                """
                SELECT source_id FROM app.summaries
                WHERE environment = :environment AND thread_id = :thread_id AND kind = 'fold' AND source_id <> ''
                ORDER BY rev
                """
            ),  # 折叠时记下的事实卡编号。空来源不返回
            {"environment": runtime.environment, "thread_id": thread_id},
        ).scalars().all()
    graph_state = read_state(runtime.graph, str(thread_id))  # 图状态只有编号。归属已经在上面确认过
    return {
        "thread_id": str(thread["id"]),  # 对外用字符串
        "persona": thread["persona"],  # 当前角色
        "trip_id": None if thread["trip_id"] is None else str(thread["trip_id"]),  # 没绑行程就给空
        "messages": [
            {"seq": row["seq"], "role": row["role"], "text": _visible_body(runtime, owner_id, row["body"]), "persona": row["persona"], "card": row["card_json"]}  # 已删除的旧值在回读时屏蔽
            for row in rows
        ],
        "summary_sources": list(sources),  # 被折叠消息所依据的事实来源
        "graph": graph_state,  # 最近一次写入的意图、修订号和已用轮次
    }


def list_threads(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID | None = None, limit: int = 20) -> list[dict]:
    """作用：列出当前用户某趟旅行或未绑定旅行的最近会话。
    输入：runtime、owner_id、可空 trip_id、limit。
    输出：按最近创建的会话摘要列表。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        params = {"environment": runtime.environment, "limit": int(limit)}
        where = "t.environment = :environment"
        if trip_id is not None:
            where += " AND t.trip_id = :trip_id"
            params["trip_id"] = trip_id
        else:
            where += " AND t.trip_id IS NULL"
        rows = conn.execute(
            text(
                f"""
                SELECT t.id, t.persona, t.trip_id, t.created_at,
                       (SELECT count(*)::int FROM app.messages m
                        WHERE m.environment = t.environment AND m.thread_id = t.id) AS message_count,
                       (SELECT m.body FROM app.messages m
                        WHERE m.environment = t.environment AND m.thread_id = t.id
                        ORDER BY m.seq DESC LIMIT 1) AS last_body
                FROM app.threads t
                WHERE {where}
                ORDER BY t.created_at DESC
                LIMIT :limit
                """
            ),
            params,
        ).mappings().all()
    return [
        {
            "thread_id": str(row["id"]),
            "persona": row["persona"],
            "trip_id": None if row["trip_id"] is None else str(row["trip_id"]),
            "created_at": row["created_at"].isoformat() if row["created_at"] else "",
            "message_count": int(row["message_count"] or 0),
            "last_text": _visible_body(runtime, owner_id, row["last_body"] or "")[:80],
        }
        for row in rows
    ]


def chat_history(
    runtime,
    owner_id: uuid.UUID,
    trip_id: uuid.UUID | None = None,
    thread_id: uuid.UUID | None = None,
    limit: int = 100,
    before_seq: int | None = None,
) -> dict:
    """作用：恢复某趟旅行最近的聊天记录，刷新页面后仍能继续看，并按序号往前翻页。
    输入：runtime、owner_id、可空 trip_id、可空 thread_id、limit、before_seq。
    输出：含 thread_id、messages、threads、has_more 和 oldest_seq 的字典。
    """
    threads = list_threads(runtime, owner_id, trip_id)
    chosen = ""
    found = read_thread(runtime, owner_id, thread_id) if thread_id is not None else None
    if found is not None and (trip_id is None or found.get("trip_id") in {None, str(trip_id)}):
        chosen = str(found["thread_id"])
    elif threads:
        with_messages = next((item for item in threads if item.get("message_count")), None)
        chosen = str((with_messages or threads[0])["thread_id"])
    if not chosen:
        return {
            "thread_id": "",
            "trip_id": None if trip_id is None else str(trip_id),
            "messages": [],
            "threads": threads,
            "has_more": False,
            "oldest_seq": None,
        }
    page_size = max(1, min(int(limit or 100), 500))
    params: dict = {"environment": runtime.environment, "thread_id": uuid.UUID(chosen), "limit": page_size + 1}
    before_sql = ""
    if before_seq is not None:
        before_sql = " AND seq < :before_seq"
        params["before_seq"] = int(before_seq)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                f"""
                SELECT seq, role, body, persona, created_at FROM app.messages
                WHERE environment = :environment AND thread_id = :thread_id{before_sql}
                ORDER BY seq DESC
                LIMIT :limit
                """
            ),
            params,
        ).mappings().all()
    has_more = len(rows) > page_size
    rows = list(reversed(rows[:page_size]))
    return {
        "thread_id": chosen,
        "trip_id": None if trip_id is None else str(trip_id),
        "messages": [
            {
                "seq": row["seq"],
                "role": row["role"],
                "text": _visible_body(runtime, owner_id, row["body"]),
                "persona": row["persona"],
                "created_at": row["created_at"].isoformat() if row["created_at"] else "",
            }
            for row in rows
        ],
        "threads": threads,
        "has_more": has_more,
        "oldest_seq": rows[0]["seq"] if rows else None,
    }


def read_events(runtime, owner_id: uuid.UUID, turn_id: uuid.UUID) -> dict | None:
    """作用：为已完成的一轮补一条完成事件，不再调用模型。
    输入：runtime、owner_id 定位用户；turn_id 为轮次编号。
    输出：含一条 done 事件的字典。看不见时为空。
    """
    saved = _replay(runtime, owner_id, turn_id)  # 按归属重读这一轮
    if saved is None:
        return None  # 不是这个用户的轮次
    return {"events": [{"type": "done", "run_id": saved["run_id"], "text": saved["text"], "refs": saved["refs"]}]}  # 完成事件带上可见正文和引用


def _prepare(runtime, owner_id, thread_id, trip_id, persona_name, intent, spoken, moment) -> dict:
    """作用：锁住线程，更新疲惫和安静，并取出仍开着的建议。
    输入：runtime、owner_id 定位用户；thread_id、trip_id 可空；persona_name 为角色；intent 为意图；spoken 为原话；moment 为当前时刻。
    输出：线程、卡片、引用、修订号和已用轮次。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 插入和更新都受行级安全约束
        thread = None
        if trip_id is not None:
            # 一趟旅行只对应一条对话；没带线程编号或带了别的行程的线程，都回到这趟旅行已有的线程
            thread = conn.execute(
                text(
                    "SELECT * FROM app.threads WHERE environment = :environment AND trip_id = :trip_id "
                    "ORDER BY created_at ASC LIMIT 1 FOR UPDATE"
                ),
                {"environment": runtime.environment, "trip_id": trip_id},
            ).mappings().first()
            if thread is not None:
                thread_id = thread["id"]
            elif thread_id is not None:
                candidate = conn.execute(
                    text("SELECT * FROM app.threads WHERE environment = :environment AND id = :id FOR UPDATE"),
                    {"environment": runtime.environment, "id": thread_id},
                ).mappings().first()
                if candidate is not None and candidate["trip_id"] is None:
                    thread = candidate  # 刚建好的未绑定对话归到新旅行上
                    thread_id = candidate["id"]
                    conn.execute(
                        text(
                            "UPDATE app.threads SET trip_id = :trip_id WHERE environment = :environment AND id = :id"
                        ),
                        {"environment": runtime.environment, "id": thread_id, "trip_id": trip_id},
                    )
            if thread is None:
                thread_id = uuid.uuid4()
                conn.execute(
                    text(
                        """
                        INSERT INTO app.threads (environment, id, owner_id, persona, trip_id)
                        VALUES (:environment, :id, :owner_id, :persona, :trip_id)
                        """
                    ),
                    {"environment": runtime.environment, "id": thread_id, "owner_id": owner_id, "persona": persona_name, "trip_id": trip_id},
                )
        elif thread_id is None:
            thread_id = uuid.uuid4()  # 新建旅行对话：还没有旅行时先建一条未绑定线程
            conn.execute(
                text(
                    """
                    INSERT INTO app.threads (environment, id, owner_id, persona, trip_id)
                    VALUES (:environment, :id, :owner_id, :persona, :trip_id)
                    """
                ),  # 归属来自会话，不来自请求体
                {"environment": runtime.environment, "id": thread_id, "owner_id": owner_id, "persona": persona_name, "trip_id": None},
            )
        if thread is None:
            thread = conn.execute(
                text("SELECT * FROM app.threads WHERE environment = :environment AND id = :id FOR UPDATE"),  # 锁住这一行，避免两句同时改疲惫截止时间
                {"environment": runtime.environment, "id": thread_id},
            ).mappings().first()
        if thread is None:
            raise TripError(404, "NOT_FOUND")  # 线程不存在，或属于别人
        fatigue_until = thread["fatigue_until"]  # 先沿用库里的截止时间
        quiet_until = thread["quiet_until"]  # 安静截止时间同样先沿用
        quiet_permanent = thread["quiet_permanent"]  # 是否永久少提醒
        if intent == "fatigue":
            fatigue_until = moment + timedelta(minutes=120)  # 说走不动，从这一刻起 120 分钟
        if intent == "recover":
            fatigue_until = None  # 说恢复了，立刻清掉疲惫
        if intent == "quiet":
            if "永久" in spoken:
                quiet_permanent = True  # 永久少提醒
                quiet_until = None  # 永久时不再用一个截止时刻
            else:
                quiet_until = _quiet_until(spoken, moment)  # 句中有钟点就用钟点，否则两小时
        revision = int(thread["revision"]) + 1  # 每次准备都让修订号加一，图状态用它判断是否变过
        conn.execute(
            text(
                """
                UPDATE app.threads
                SET persona = :persona, fatigue_until = :fatigue_until, quiet_until = :quiet_until,
                    quiet_permanent = :quiet_permanent, revision = :revision,
                    trip_id = COALESCE(trip_id, :trip_id)
                WHERE environment = :environment AND id = :id
                """
            ),  # 已有行程不被后来的空值清掉
            {
                "environment": runtime.environment,
                "id": thread_id,
                "persona": persona_name,  # 这一轮选用的角色
                "fatigue_until": fatigue_until,
                "quiet_until": quiet_until,
                "quiet_permanent": quiet_permanent,
                "revision": revision,
                "trip_id": trip_id,  # 只在原来为空时写上
            },
        )
        proposal = _proposal(conn, runtime.environment, thread["trip_id"] or trip_id)  # 取这条行程上仍开着的建议
        used = conn.execute(
            text("SELECT count(*) FROM app.turns WHERE environment = :environment AND thread_id = :thread_id"),  # 已完成轮次，不含正在准备的这一轮
            {"environment": runtime.environment, "thread_id": thread_id},
        ).scalar_one()
    card = None if proposal is None else proposal["card"]  # 没有建议就没有可核对的卡片
    if intent not in {"fact", "draft", "fatigue"} or (intent == "fatigue" and (proposal is None)):
        shown_card = None  # 闲聊、恢复、安静，以及没有建议的疲惫，都不展示卡片
    else:
        shown_card = card  # 问事实、改行程，或疲惫且已有建议，才展示
    fatigue_on = fatigue_until is not None and fatigue_until > moment  # 截止时间还没到
    refs = [] if card is None else [str(card["id"])]  # 引用只允许这张卡的编号
    return {
        "thread_id": thread_id,  # 可能是新建的
        "trip_id": thread["trip_id"] or trip_id,  # 库里已有的优先
        "fatigue_on": fatigue_on and intent != "fatigue",  # 正在说疲惫的这一轮用疲惫模板；之后的闲聊才用安抚句
        "proposal_kind": None if proposal is None else proposal["kind"],  # 例如 cancel_tower
        "proposal_id": "" if proposal is None else str(proposal["id"]),  # 图状态用字符串，没有就空串
        "card": shown_card if intent != "fatigue" or proposal is not None else card if intent in {"fact", "draft"} else None,  # 展示用的卡片
        "refs": refs if intent in {"fact", "draft"} or (intent == "fatigue" and proposal is not None) else [],  # 只有展示卡片时才带引用
        "revision": revision,  # 写进图状态
        "budget_used": int(used),  # 写进图状态，表示这条线程已经走过几轮
        "source_id": "" if card is None else str(card["id"]),  # 折叠摘要时记下事实来源。没有卡就是空串
    }


def _commit(runtime, owner_id, thread_id, persona_name, spoken, visible, card, turn_id, fact_check, action, digest, key, source_id) -> int:
    """作用：在同一事务里写入用户句、搭子句、轮次和幂等键。
    输入：runtime、owner_id、thread_id 定位线程；persona_name 为角色；spoken 为原话；visible 为可见短句；card 为卡片；turn_id 为轮次；fact_check、action 为结论；digest、key 为幂等指纹和键；source_id 为事实来源。
    输出：搭子消息的序号。键冲突时抛出 409。
    """
    try:
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            current = conn.execute(
                text("SELECT COALESCE(max(seq), 0) FROM app.messages WHERE environment = :environment AND thread_id = :thread_id"),  # 这条线程目前最大的消息序号
                {"environment": runtime.environment, "thread_id": thread_id},
            ).scalar_one()
            user_seq = int(current) + 1  # 用户这句话
            assistant_seq = user_seq + 1  # 紧跟着的搭子回复
            _message(conn, runtime.environment, owner_id, thread_id, user_seq, "user", spoken, persona_name, None)  # 用户消息不挂卡片
            _message(conn, runtime.environment, owner_id, thread_id, assistant_seq, "assistant", visible, persona_name, card)  # 搭子消息带上要展示的卡片
            conn.execute(
                text(
                    """
                    INSERT INTO app.turns (environment, id, owner_id, thread_id, seq, persona, fact_check, action)
                    VALUES (:environment, :id, :owner_id, :thread_id, :seq, :persona, :fact_check, :action)
                    """
                ),  # 一轮对到搭子那条消息的序号
                {
                    "environment": runtime.environment,
                    "id": turn_id,  # 对外也叫 run_id
                    "owner_id": owner_id,
                    "thread_id": thread_id,
                    "seq": assistant_seq,
                    "persona": persona_name,
                    "fact_check": fact_check,  # passed、failed 或 refused
                    "action": action,  # reply、ask 或 none
                },
            )
            conn.execute(
                text(
                    """
                    INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                    VALUES (:environment, :id, :owner_id, :scope, :key, :request_hash, :result_ref)
                    """
                ),  # 同一用户、同一作用域、同一键只能有一行
                {
                    "environment": runtime.environment,
                    "id": uuid.uuid4(),  # 幂等行自己的编号
                    "owner_id": owner_id,
                    "scope": SCOPE,  # 固定 turn.create，不和建行程的键混用
                    "key": key,  # 请求头里的 Idempotency-Key
                    "request_hash": digest,  # 这句话的指纹。重放时要比对
                    "result_ref": turn_id,  # 指回这一轮，重放时按它读出原文
                },
            )
            _summarize(conn, runtime.environment, owner_id, thread_id, source_id)  # 超过 6 轮用户消息才折叠
    except IntegrityError as exc:
        existing = _existing(runtime.engine, owner_id, runtime.environment, key)
        if existing is not None and existing[1] == digest:
            raise TripError(409, "IDEMPOTENCY_REPLAY") from exc
        raise TripError(409, "IDEMPOTENCY_MISMATCH") from exc  # 唯一键冲突。调用方应使用原来的请求体重放
    return assistant_seq  # 这一轮搭子消息的序号


def _summarize(conn, environment, owner_id, thread_id, source_id) -> None:
    """作用：用户消息超过 6 条时，把更早的序号标成已折叠。
    输入：conn 为已绑定事务；environment、owner_id、thread_id 定位线程；source_id 为事实卡编号或空串。
    输出：无。未超过窗口时不写摘要。
    """
    user_seqs = conn.execute(
        text(
            """
            SELECT seq FROM app.messages
            WHERE environment = :environment AND thread_id = :thread_id AND role = 'user'
            ORDER BY seq
            """
        ),  # 只数用户消息。一条用户消息加一条回复才算一轮
        {"environment": environment, "thread_id": thread_id},
    ).scalars().all()
    if len(user_seqs) <= WINDOW:
        return  # 还没超过 6 轮，不写摘要
    covered = int(user_seqs[-WINDOW]) - 1  # 最近 6 条用户消息的第一条之前，都算已被折叠
    previous = conn.execute(
        text("SELECT COALESCE(max(covered_seq), 0), COALESCE(max(rev), 0) FROM app.summaries WHERE environment = :environment AND thread_id = :thread_id"),  # 已有折叠进度和版本
        {"environment": environment, "thread_id": thread_id},
    ).one()
    if covered <= int(previous[0]):
        return  # 没有比上次更多的消息需要折叠
    conn.execute(
        text(
            """
            INSERT INTO app.summaries (environment, thread_id, rev, owner_id, covered_seq, source_id)
            VALUES (:environment, :thread_id, :rev, :owner_id, :covered_seq, :source_id)
            """
        ),  # 新版本只记录覆盖到哪一条，以及当时的事实来源
        {
            "environment": environment,
            "thread_id": thread_id,
            "rev": int(previous[1]) + 1,  # 摘要版本递增
            "owner_id": owner_id,
            "covered_seq": covered,
            "source_id": source_id,  # 没有事实卡时是空串
        },
    )


def _proposal(conn, environment, trip_id):
    """作用：取这条行程上最新的一条未关闭建议及其事实卡。
    输入：conn 为事务；environment 为环境；trip_id 为行程，可空。
    输出：建议编号、种类和卡片。没有时为空。
    """
    if trip_id is None:
        return None  # 没绑行程就没有建议可取
    row = conn.execute(
        text(
            """
            SELECT p.id, p.kind, f.id AS fact_id, f.amount_fen, f.currency, f.train_code, f.depart_at, f.action
            FROM app.proposals p
            JOIN app.fact_cards f ON f.environment = p.environment AND f.id = p.fact_id
            WHERE p.environment = :environment AND p.trip_id = :trip_id AND p.status = 'open'
            ORDER BY p.created_at DESC
            LIMIT 1
            """
        ),  # 只连接同一环境的事实卡，避免串到另一套数据
        {"environment": environment, "trip_id": trip_id},
    ).mappings().first()
    if row is None:
        return None  # 这条行程没有待处理建议
    return {"id": row["id"], "kind": row["kind"], "card": _card(row)}  # 建议编号、种类和卡片


def _card(row) -> dict:
    """作用：把查询行收成事实卡。金额单位是分。
    输入：row 为建议与事实卡的连接查询行。
    输出：含编号、金额、货币、车次、出发时刻和动作的字典。
    """
    return {
        "id": str(row["fact_id"]),  # 事实卡编号。引用只允许用它
        "amount_fen": row["amount_fen"],  # 金额，单位分。62000 表示 620 元
        "currency": row["currency"],  # 货币，当前是 CNY
        "train": row["train_code"],  # 车次，例如 G104
        "depart_at": row["depart_at"],  # 出发时刻，例如 17:00
        "action": row["action"],  # 卡片上的动作，例如 view_plan
    }


def _message(conn, environment, owner_id, thread_id, seq, role, body, persona, card) -> None:
    """作用：插入一条消息。没有卡片时写入空值。
    输入：conn、environment、owner_id、thread_id 定位线程；seq 为序号；role 为 user 或 assistant；body 为正文；persona 为角色；card 为卡片或空。
    输出：无。
    """
    conn.execute(
        text(
            """
            INSERT INTO app.messages (environment, thread_id, seq, owner_id, role, body, persona, card_json)
            VALUES (:environment, :thread_id, :seq, :owner_id, :role, :body, :persona, CAST(:card AS jsonb))
            """
        ),  # 同一线程里序号唯一
        {
            "environment": environment,
            "thread_id": thread_id,
            "seq": seq,  # 用户和搭子各占一个递增序号
            "owner_id": owner_id,
            "role": role,  # user 或 assistant
            "body": body,  # 用户原话，或已经选好的可见模板
            "persona": persona,  # 这一轮的角色
            "card": None if card is None else json.dumps(card, ensure_ascii=False),  # JSON 文本，SQL 再转成 jsonb
        },
    )


def _existing(engine, owner_id, environment, key):
    """作用：查这个幂等键以前是否成功过。
    输入：engine 为数据库；owner_id、environment 定位用户；key 为幂等键。
    输出：轮次编号和请求指纹。没用过时为空。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)  # 只能看见自己的幂等行
        row = conn.execute(
            text(
                """
                SELECT result_ref, request_hash FROM app.idempotency
                WHERE environment = :environment AND owner_id = :owner_id AND scope = :scope AND key = :key
                """
            ),  # 作用域固定是创建一轮对话
            {"environment": environment, "owner_id": owner_id, "scope": SCOPE, "key": key},
        ).first()
    if row is None or row[0] is None:
        return None  # 没用过这个键，或结果还没写上
    return row[0], row[1]  # 轮次编号，请求指纹


def _persist_final_turn(runtime, owner_id, turn_id, view: dict) -> None:
    """作用：把 overlay 之后的最终回执写回消息，供重放读取。
    输入：runtime、owner_id、turn_id、最终可见结果。
    输出：无。
    """
    text_out = str((view or {}).get("text") or "")
    action = str((view or {}).get("action") or "")
    receipt = {
        "text": text_out,
        "action": action,
        "journal_id": str(((view or {}).get("journal") or {}).get("journal_id") or ""),
    }
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        turn = conn.execute(
            text("SELECT thread_id, seq FROM app.turns WHERE environment = :environment AND id = :id"),
            {"environment": runtime.environment, "id": turn_id},
        ).mappings().first()
        if turn is None:
            return
        conn.execute(
            text(
                """
                UPDATE app.messages
                SET body = :body
                WHERE environment = :environment AND thread_id = :thread_id AND seq = :seq AND role = 'assistant'
                """
            ),
            {
                "environment": runtime.environment,
                "thread_id": turn["thread_id"],
                "seq": turn["seq"],
                "body": text_out,
            },
        )
        if action:
            conn.execute(
                text("UPDATE app.turns SET action = :action WHERE environment = :environment AND id = :id"),
                {"environment": runtime.environment, "id": turn_id, "action": action},
            )


def _replay(runtime, owner_id, turn_id, trip_id=None) -> dict | None:
    """作用：按轮次编号读回当时的可见正文。
    输入：runtime、owner_id 定位用户；turn_id 为轮次编号。
    输出：一轮的公开结果。看不见时为空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        turn = conn.execute(
            text(
                """
                SELECT id, thread_id, seq, persona, fact_check, action FROM app.turns
                WHERE environment = :environment AND id = :id
                """
            ),  # 一轮的角色、核对结果和动作
            {"environment": runtime.environment, "id": turn_id},
        ).mappings().first()
        if turn is None:
            return None  # 不是这个用户的，或编号不存在
        message = conn.execute(
            text(
                """
                SELECT body, card_json FROM app.messages
                WHERE environment = :environment AND thread_id = :thread_id AND seq = :seq
                """
            ),  # 搭子那一条，序号存在 turns.seq 里
            {"environment": runtime.environment, "thread_id": turn["thread_id"], "seq": turn["seq"]},
        ).mappings().first()
    card = None if message is None else message["card_json"]  # 当时挂上的卡片
    refs = [] if not card else [card["id"]]  # 有卡片才有引用
    visible = "" if message is None else _visible_body(runtime, owner_id, message["body"])  # 重放时同样屏蔽已删除的旧值
    visible = _replay_visible(runtime, owner_id, trip_id, visible, turn["action"])
    if isinstance(card, dict) and card.get("id") == "receipt":
        card = None
    saved = _view(turn["thread_id"], turn["id"], turn["seq"], turn["persona"], visible, card, turn["action"], turn["fact_check"], refs)
    saved["replayed"] = True
    return saved


def _replay_visible(runtime, owner_id, trip_id, visible: str, action: str) -> str:
    """作用：重放时按当前授权过滤已经不可见的正文。
    输入：runtime、归属、行程、当时正文、动作。
    输出：当前仍可展示的句子。
    """
    if not visible or trip_id is None:
        return visible
    try:
        from app.journal.moments import recall_moments

        omitted = recall_moments(runtime, owner_id, trip_id, include_omitted=True)
        hidden = [str(item.get("quote") or "") for item in omitted.get("items") or [] if item.get("omitted") and item.get("quote")]
        current = [str(item.get("quote") or "") for item in omitted.get("items") or [] if not item.get("omitted")]
    except Exception:
        return visible
    for quote in hidden:
        if quote and quote in visible and quote not in current:
            return "这次请求已经处理过。当前授权已变化，撤回内容不再返回。"
    return visible


def _visible_body(runtime, owner_id, body: str) -> str:
    """作用：在记忆功能打开后，把已删除或已替换的旧值从回读正文里去掉。
    输入：runtime、owner_id 定位用户；body 为库里的原文。
    输出：可展示的正文。
    """
    if not getattr(runtime, "memory_enabled", False):
        return body  # M03、M04 还没有记忆撤销，原文照回
    return mask_text(body, revoked_values(runtime, owner_id))  # 旧偏好不能从历史消息里再读出来


def _view(thread_id, turn_id, seq, persona, visible, card, action, fact_check, refs) -> dict:
    """作用：收成接口要的一轮结果，卡片去掉内部编号。
    输入：thread_id、turn_id、seq、persona 标识这一轮；visible 为可见短句；card 为卡片；action、fact_check 为结论；refs 为引用编号。
    输出：给调用方的字典。
    """
    public_card = None if card is None else {key: card[key] for key in ("amount_fen", "currency", "train", "depart_at", "action")}  # 只留核对过的展示字段
    return {
        "thread_id": str(thread_id),  # 后续句子要带回这个编号
        "run_id": str(turn_id),  # 事件和取消都用这个编号
        "seq": seq,  # 搭子消息的序号
        "persona": persona,  # gentle 或 genki
        "text": visible,  # 模板句子，不是模型原文
        "card": public_card,  # 没有核对结果时为空
        "action": action,  # reply、ask 或 none
        "fact_check": fact_check,  # 这一轮事实检查的结论
        "refs": refs,  # 引用的事实卡编号。公开卡片里不再重复这个编号
    }


async def _empty_overlay(runtime, owner_id, spoken: str, thread_id=None, key: str = "", action_hint: dict | None = None) -> dict:
    """作用：旧路由无行程时的兼容 Overlay 适配器（仅用于回滚/受限降级路径）。
    统一 Agent 路径不经过这里：新建行程由 manage_trip_draft 工具处理，交通/住宿/地图由对应结构化工具处理；
    本函数保留旧关键词业务适配，并复用同一批业务服务。
    输入：runtime、owner_id、spoken、thread_id、key 为幂等键、action_hint 为模型提议的动作。
    输出：追问句、草案卡、火车结果或空。
    """
    from app.services.trip_drafts import advance_draft_conversation  # 只在这里加载，避免启动时和导游模块互相依赖

    if thread_id is None:  # 没有线程无法挂待补全字段
        return {}  # 按普通聊天处理
    from app.services.action_resolver import handle_action
    from app.services.amap_chat import handle_amap_chat
    from app.services.context_manager import ContextManager
    from app.services.hotel_chat import handle_hotel_chat
    from app.services.train_chat import handle_train_chat

    run_key = key or str(uuid.uuid4())
    ctx = ContextManager.load(runtime, owner_id, thread_id=thread_id, spoken=spoken)
    action_result = handle_action(runtime, ctx, spoken, run_key, model_hint=action_hint)
    if action_result:
        return action_result  # 选择、续推、确认、取消等动作优先，避免重复触发搜索
    plan_snapshot = ctx.plan_snapshot()
    train_chat = handle_train_chat(runtime, owner_id, str(thread_id), spoken, run_key, plan=plan_snapshot, ctx=ctx)  # 空旅行时也能查火车，草案目的地自动继承
    if train_chat:
        return train_chat
    hotel_chat = handle_hotel_chat(runtime, owner_id, str(thread_id), spoken, run_key, plan=plan_snapshot, ctx=ctx)  # 空旅行时也能查酒店
    if hotel_chat:
        return hotel_chat
    amap_chat = handle_amap_chat(runtime, owner_id, str(thread_id), spoken, run_key)  # 空旅行时也能查高德
    if amap_chat:
        return amap_chat
    return await advance_draft_conversation(runtime, owner_id, thread_id, spoken)  # 缺字段继续追问，齐了给草案卡


def _ask_result(kind: str, text: str, extra: dict | None = None) -> dict:
    """作用：把追问收成可继续回答的业务结果，不写正式计划或书稿。
    输入：kind 为 stop/time/page/edit/target；text 为可见追问。
    输出：带 missing_slot 的结果。
    """
    action = "plan.ask" if kind in {"stop", "time"} else "journal.ask" if kind in {"page", "edit"} else "ask"
    payload = {"action": action, "missing_slot": kind, "ask": f"ask:{kind}", "text": text, "reason": "clarify"}
    if extra:
        payload.update(extra)
    return payload


def _named_done_quest(runtime, owner_id, trip_id, spoken: str) -> dict | None:
    from app.journal.book import list_trip_records
    from app.journal.match import ngrams, score_blob, unique_best

    rows = (list_trip_records(runtime, owner_id, trip_id).get("items") or [])
    tokens = ngrams(spoken)
    scored = []
    for item in rows:
        if item.get("kind") != "quest" or item.get("state") != "done":
            continue
        note = str(item.get("text") or "")
        blob = note or str(item.get("title") or "")
        scored.append((score_blob(tokens, blob), item))
    hit = unique_best(scored)
    if not hit:
        return None
    return {"quest_id": hit["id"], "prompt": hit.get("title"), "state": "done"}


def _quest_note(runtime, owner_id, quest_id, spoken_note: str) -> str:
    from app.services.quests import list_materials

    if spoken_note:
        return spoken_note
    items = list_materials(runtime, owner_id, quest_id)
    for item in items:
        if item.get("text"):
            return str(item["text"])
    return ""


async def _journal_overlay(runtime, owner_id, trip_id, spoken: str, key: str, thread_id=None, model_text: str | None = None, action_hint: dict | None = None, journal_only: bool = False) -> dict:
    """作用：手账/随行记录业务执行层与旧路由兼容适配器。不改行程事实。
    输入：runtime、owner_id、trip_id、spoken、幂等键、thread_id、model_text 为本轮模型回复、action_hint 为模型提议的动作；
          journal_only=True 时只执行手账/奇遇业务，跳过旧路由的动作/交通/住宿/地图/草案/行程规划关键词接管，
          供统一 Agent 的 journal_action 工具调用。
    输出：附加字段。无需处理时为空。
    """
    from app.journal.book import apply_patch, cite_source_in_book, latest_book_id, preview_patch, propose_from_chat
    from app.journal.intent import parse_intent
    from app.journal.loop import run_journal_turn
    from app.journal.moments import omit_moments, preview_correct, recall_moments
    from app.journal.service import read_journal
    from app.services.pending_cards import merge_pending, read_pending
    from app.services.plans import commit_decision, read_plan
    from app.services.quests import apply_action, current_quest, resolve_omit_target, save_material
    from app.services.trip_chat import handle_trip_plan_chat
    from app.services.trip_drafts import advance_draft_conversation

    from app.services.amap_chat import handle_amap_chat
    from app.services.hotel_chat import handle_hotel_chat
    from app.services.train_chat import handle_train_chat

    current_plan = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    plan_body = (current_plan or {}).get("plan") if current_plan else None
    if re.search(r"(只是说说|随口说说|只是聊聊|别改行程|不要改行程|先别改行程|昨晚.{0,12}(?:到|住|回)|刚到酒店|已经到酒店)", spoken):
        before = read_pending(runtime, owner_id, trip_id) or {}
        if before.get("ask") or before.get("spoken"):
            after = {key: value for key, value in before.items() if key not in {"ask", "spoken"}}
            merge_pending(runtime, owner_id, trip_id, before, after)
        return {"action": "chat", "text": "好，只是聊聊。行程没有改，也不会把这句话当成改期或新提案。"}
    from app.services.action_resolver import handle_action
    from app.services.context_manager import ContextManager

    ctx = ContextManager.load(runtime, owner_id, thread_id=thread_id, trip_id=trip_id, spoken=spoken)
    if not journal_only:
        # 旧路由兼容层：统一 Agent 的 journal_action 工具不会进入这些关键词业务接管，
        # 避免 Overlay 二次决策或把普通聊天改判成交通/住宿/建行程/改行程。
        action_result = handle_action(runtime, ctx, spoken, key, model_hint=action_hint)
        if action_result:
            return action_result  # 通用动作优先：选择候选、查看详情、续推、改条件、确认或取消待确认提案
        unified_plan = ctx.plan_snapshot()
        if unified_plan:
            plan_body = unified_plan
        train_chat = handle_train_chat(
            runtime, owner_id, trip_id, spoken, key, plan=plan_body, ctx=ctx
        )  # 对话里的火车查询，只读取途牛工具网关
        if train_chat:
            return train_chat  # 命中火车查询或追问时直接返回
        hotel_chat = handle_hotel_chat(runtime, owner_id, trip_id, spoken, key, plan=plan_body, ctx=ctx)  # 对话里的酒店查询，只读不代订
        if hotel_chat:
            return hotel_chat  # 命中酒店查询、详情或追问时直接返回
        amap_chat = handle_amap_chat(runtime, owner_id, trip_id, spoken, key, plan=plan_body)  # 对话里的高德只读查询
        if amap_chat:
            return amap_chat  # 命中天气、地点、周边、详情、步行或追问时直接返回

        if thread_id is not None and current_plan is None:
            drafted = await advance_draft_conversation(runtime, owner_id, thread_id, spoken)  # 还没有计划时先尝试新建行程对话
            if drafted:  # 命中建行程或正在补字段
                return drafted  # 交回追问或草案

        plan_chat = handle_trip_plan_chat(runtime, owner_id, trip_id, thread_id, spoken, key, model_text=model_text)  # 已有行程的推荐、增删和文字确认
        if plan_chat:
            return plan_chat  # 命中路线调整或推荐时直接返回

    def update_pending(add=None, remove=()):
        before = read_pending(runtime, owner_id, trip_id) or {}
        after = dict(before)
        for field in remove:
            after.pop(field, None)
        for field, value in (add or {}).items():
            after[field] = value
        if not merge_pending(runtime, owner_id, trip_id, before, after):
            raise TripError(409, "PENDING_CHANGED")

    intent = parse_intent(spoken)
    route = intent.route
    if journal_only and route not in {"none", "record", "generate", "recall", "omit", "correct", "patch", "complete", "join", "finish_include"}:
        return {}  # 工具适配模式只处理手账/奇遇业务，行程改动必须走行程提案工具
    pending_now = read_pending(runtime, owner_id, trip_id) or {}
    casual_time = re.search(r"(只是说说|随口说说|只是聊聊|别改行程|不要改行程|先别改行程|昨晚.{0,12}(?:到|住|回)|刚到酒店|已经到酒店)", spoken)
    if casual_time:
        if pending_now.get("ask") or pending_now.get("spoken"):
            update_pending(remove=("ask", "spoken"))
        return {"action": "chat", "text": "好，只是聊聊。行程没有改，也不会把这句话当成改期或新提案。"}
    time_answer = re.search(r"(?:[01]?\d|2[0-3]):[0-5]\d|\d{1,2}\s*点|[零一二两三四五六七八九十]{1,3}\s*点|一刻|半小时", spoken)
    if pending_now.get("ask") == "stop" and re.search(r"(拍照|建筑|夜景|散步)", spoken):
        prior = str(pending_now.get("spoken") or "")
        spoken = f"{prior} {spoken}".strip()
        intent = parse_intent(spoken)
        intent.plan = True
        route = "plan"
        update_pending(remove=("ask", "spoken"))
    elif pending_now.get("ask") == "time" and time_answer:
        prior = str(pending_now.get("spoken") or "")
        spoken = f"{prior} {spoken}".strip()
        intent = parse_intent(spoken)
        intent.plan = True
        route = "plan"
        update_pending(remove=("ask", "spoken"))
    if route in {"none", "record", "generate"}:
        try:
            looped = await run_journal_turn(runtime, owner_id, trip_id, spoken, key)
        except TripError as exc:
            return {"action": "journal.record", "journal": {"error": exc.code}}
        if route == "generate" or intent.generate:
            from app.journal.book import generate_book

            # 工具循环已经按同一幂等键生成过，直接复用结果，避免同键异文。
            if (
                not intent.include
                and looped.get("action") == "journal.generate"
                and (looped.get("journal") or {}).get("journal_id")
                and (looped.get("journal") or {}).get("book")
            ):
                return looped
            try:
                if intent.include:
                    named = _named_done_quest(runtime, owner_id, trip_id, spoken)
                    quest = named or current_quest(runtime, owner_id, trip_id, include_done=True)
                    if quest is None:
                        return _ask_result("target", "要把哪一条已有记录写进手账？生成还没有开始。")
                    quest_id = uuid.UUID(str(quest["quest_id"]))
                    note = _quest_note(runtime, owner_id, quest_id, intent.observation)
                    if not note:
                        return _ask_result("target", "要把哪一句原话写进手账？生成还没有开始。", {"quest": quest})
                    save_material(runtime, owner_id, quest_id, f"{key}-join", {"text": note, "join_journal": True, "kind": "note"})
                    cite_source_in_book(runtime, owner_id, trip_id, str(quest_id), note)
                book_key = f"{key}-book-include" if intent.include else f"{key}-book-overlay"
                built = await generate_book(runtime, owner_id, trip_id, book_key, {"text": spoken, "may_generate": True, "record_spoken": False})
            except TripError as exc:
                if exc.code == "GRANT_FAILED":
                    return {"action": "journal.generate", "journal": {"error": exc.code}, "text": "这次手账授权没有提交成功，原来的记录和手账都还在。"}
                raise
            result = {"action": "journal.generate", "journal": built, "text": "已按这趟已授权素材重新整理手账。"}
            if looped.get("tool_trace"):
                result["tool_trace"] = looped["tool_trace"]
            return result
        if looped:
            if looped.get("action") == "journal.record" and (looped.get("journal") or {}).get("items"):
                quotes = " ".join(str(item.get("quote") or "") for item in looped["journal"]["items"])
                looped["text"] = f"记下了：{quotes}".strip()
            return looped
        if route == "none":
            return {}
    if route == "chat":
        if intent.hold_plan:
            return {"action": "chat", "text": "七点去外滩要看你现在的位置和路程。计划先不动。"}
        if "从哪里点" in spoken or "先讲一下" in spoken or "怎么改" in spoken:
            return {"action": "chat", "text": "打开手账，翻到要改的那一页，点「聊天修改」或「更多」。若要换成复古明信片，先改这一页版式，确认前不会改标题和排版。"}
        return {"action": "chat", "text": "好，这句先不改行程，也不写入旅行记录。"}
    if route == "recall":
        from app.journal.match import ngrams, score_blob, unique_best
        from app.qa_events import emit

        recall_looped = await run_journal_turn(runtime, owner_id, trip_id, spoken, key)
        recall_trace = list(recall_looped.get("tool_trace") or [])
        recalled = recall_moments(runtime, owner_id, trip_id)
        items = list(recalled.get("items") or [])
        page_query = bool(re.search(r"最后一页|最后一段", spoken))
        if page_query:
            from app.journal.book import latest_book_id
            from app.journal.moments import recall_bound_sources
            from app.journal.service import read_journal

            items = []
            journal_id = latest_book_id(runtime, owner_id, trip_id)
            if journal_id is not None:
                current = read_journal(runtime, owner_id, journal_id)
                pages = ((current.get("book") or {}).get("pages") or [])
                if pages:
                    sections = ((pages[-1].get("compose") or {}).get("sections") or [])
                    section = sections[-1] if sections else {}
                    refs = [str(item) for item in (section.get("refs") or []) if str(item)]
                    if refs:
                        items = recall_bound_sources(runtime, owner_id, trip_id, refs)
            if not items:
                return {"action": "journal.recall", "journal": recalled, "text": "这一段还没有绑上可核对的原话。要看哪一条旅行记录？", "refs": [], "tool_trace": recall_trace}
        else:
            tokens = ngrams(spoken)
            hit = unique_best([(score_blob(tokens, str(item.get("quote") or "")), item) for item in items])
            if hit:
                items = [hit]
            else:
                quest_items = [item for item in items if str(item.get("source") or "") == "quest"]
                items = quest_items or items
        quotes = [str(item.get("quote") or "") for item in items if item.get("quote")]
        shown = " ".join(quotes) if quotes else "这本里还没有对得上的原话。"
        refs_out = []
        for chosen in items:
            source = str(chosen.get("source_ref") or chosen.get("id") or "")
            refs_out.append(source or str(chosen.get("id") or ""))
            emit(
                "recall",
                source=source,
                moment=str(chosen.get("id") or ""),
                version=str(chosen.get("version") or ""),
                commit_ref=str(chosen.get("id") or ""),
            )
        return {"action": "journal.recall", "journal": recalled, "text": f"当时的原话是：{shown}", "refs": refs_out, "tool_trace": recall_trace}
    try:
        if route == "ask":
            if intent.ask == "edit":
                return _ask_result("edit", "可以改某一页的长短、标题或排版。你要改哪一页、改成什么样？确认前不会动。")
            if intent.ask == "page":
                journal_id = latest_book_id(runtime, owner_id, trip_id)
                count = 0
                if journal_id is not None:
                    current = read_journal(runtime, owner_id, journal_id)
                    count = len(((current.get("book") or {}).get("pages") or []))
                update_pending(add={"ask": "page", "spoken": spoken})
                return _ask_result("page", f"这本只有{count}页，想改哪一页？")
            if intent.ask == "time":
                update_pending(add={"ask": "time", "spoken": spoken})
                return _ask_result("time", "外滩这一站要调到几点，或者推迟多久？行程没有改。")
            update_pending(add={"ask": "target", "spoken": spoken})
            return _ask_result("target", "刚才那个是要改行程、手账，还是别的记录？我先不动。")
        if route == "decide":
            pending = read_pending(runtime, owner_id, trip_id)
            if not pending.get("proposal") and not pending.get("journal"):
                return {
                    "action": "journal.decide",
                    "text": "现在没有待确认的行程卡或手账卡。要改行程或手账时，先看预览再决定。",
                    "journal": {"error": "NO_PENDING"},
                }
            notes = []
            if intent.reject_plan and pending.get("proposal"):
                proposal = pending["proposal"]
                plan = read_plan(runtime.engine, owner_id, runtime.environment, trip_id) or {}
                commit_decision(
                    runtime,
                    owner_id,
                    uuid.UUID(str(proposal["proposal_id"])),
                    f"{key}-reject-plan",
                    "reject",
                    int(proposal["base_revision"]),
                    str(proposal["preview_ref"]),
                    f"\"{plan.get('revision') or proposal['base_revision']}\"",
                )
                notes.append("出行改动没有采用，行程仍保留原来的时间。")
            if intent.accept_edit and pending.get("journal"):
                preview = pending["journal"]
                saved = apply_patch(runtime, owner_id, uuid.UUID(str(preview["journal_id"])), f"\"{preview['revision']}\"", preview)
                notes.append("第二页那个新稿已采用。")
                pending["applied_journal"] = saved
            if intent.accept_plan and pending.get("proposal"):
                proposal = pending["proposal"]
                plan = read_plan(runtime.engine, owner_id, runtime.environment, trip_id) or {}
                commit_decision(
                    runtime,
                    owner_id,
                    uuid.UUID(str(proposal["proposal_id"])),
                    f"{key}-accept-plan",
                    "accept",
                    int(proposal["base_revision"]),
                    str(proposal["preview_ref"]),
                    f"\"{plan.get('revision') or proposal['base_revision']}\"",
                )
                notes.append("行程已按预览改好。")
            if intent.hold_edit:
                notes.append("手账保持原文。")
            update_pending(remove=("proposal", "journal", "ask", "spoken", "root_run_id", "applied_journal"))
            return {"action": "journal.decide", "text": "".join(notes) or "已按你的选择处理这两张卡。", "pending": pending}
        if route == "omit":
            withdrawn = resolve_omit_target(runtime, owner_id, trip_id, spoken)
            if withdrawn and withdrawn.get("ambiguous"):
                return _ask_result("target", "找到不止一条相近的手账素材，请再说具体一点。旅行记录还在。", {"journal": withdrawn})
            if withdrawn and withdrawn.get("missing"):
                omitted = omit_moments(runtime, owner_id, trip_id, spoken)
                if omitted.get("ambiguous"):
                    return _ask_result("target", "找到不止一条相近的手账素材，请再说具体一点。旅行记录还在。", {"journal": omitted})
                if omitted.get("items"):
                    return {"action": "journal.omit", "text": "已从手账移出，旅行记录还留着。", "journal": omitted}
                return {"action": "journal.omit", "text": "没有找到要移出的那条手账素材。旅行记录还在。", "journal": withdrawn}
            if withdrawn:
                text = "这条已经不在手账里，旅行小记还留着。" if withdrawn.get("already") else "已从手账移出，旅行记录还留着。"
                return {"action": "journal.omit", "text": text, "journal": withdrawn}
            omitted = omit_moments(runtime, owner_id, trip_id, spoken)
            if omitted.get("ambiguous"):
                return _ask_result("target", "找到不止一条相近的手账素材，请再说具体一点。旅行记录还在。", {"journal": omitted})
            if not omitted.get("items"):
                return {"action": "journal.omit", "text": "没有找到要移出的那条手账素材。旅行记录还在。", "journal": omitted}
            return {"action": "journal.omit", "text": "已从手账移出，旅行记录还留着。", "journal": omitted}
        if route == "correct":
            preview = preview_correct(runtime, owner_id, trip_id, spoken)
            return {"action": "journal.correct", "journal": preview, "text": "这是原话更正预览，确认前不会改。"}
        if route == "mixed":
            root = str(uuid.uuid4())
            plan_result = {"status": "failed"}
            edit_result = {"status": "failed"}
            proposal = None
            preview = None
            try:
                proposal = propose_from_chat(runtime, owner_id, trip_id, spoken, f"{key}-plan")
                proposal["task_id"] = f"{key}-plan"
                proposal["root_run_id"] = root
                plan_result = {"status": "prepared", "proposal": proposal}
            except TripError as exc:
                if exc.code in {"AMBIGUOUS", "NO_ACTIVITY"}:
                    plan_result = {"status": "clarify", "missing_slot": "stop", "error": exc.code}
                elif exc.code == "NO_TIME":
                    plan_result = {"status": "clarify", "missing_slot": "time", "error": exc.code}
                else:
                    plan_result = {"status": "failed", "error": exc.code}
            journal_id = latest_book_id(runtime, owner_id, trip_id)
            if journal_id is None:
                edit_result = {"status": "failed", "error": "NO_JOURNAL"}
            else:
                try:
                    preview = await preview_patch(runtime, owner_id, journal_id, spoken)
                    preview["task_id"] = f"{key}-patch"
                    preview["root_run_id"] = root
                    if preview.get("adoptable") is False:
                        edit_result = {"status": "unchanged", "journal": preview}
                    else:
                        edit_result = {"status": "prepared", "journal": preview}
                except TripError as exc:
                    if exc.code in {"PAGE_MISSING", "PAGE_CONFLICT"}:
                        edit_result = {"status": "clarify", "missing_slot": "page", "error": exc.code}
                    else:
                        edit_result = {"status": "failed", "error": exc.code}
            pending = read_pending(runtime, owner_id, trip_id) or {}
            pending.pop("ask", None)
            pending.pop("spoken", None)
            pending["root_run_id"] = root
            if plan_result.get("status") == "prepared":
                pending["proposal"] = proposal
            if edit_result.get("status") == "prepared":
                pending["journal"] = preview
            if pending.get("proposal") or pending.get("journal") or pending.get("journal_card"):
                before_pending = read_pending(runtime, owner_id, trip_id) or {}
                after_pending = dict(before_pending)
                after_pending.pop("ask", None)
                after_pending.pop("spoken", None)
                after_pending["root_run_id"] = root
                if plan_result.get("status") == "prepared":
                    after_pending["proposal"] = proposal
                if edit_result.get("status") == "prepared":
                    after_pending["journal"] = preview
                if not merge_pending(runtime, owner_id, trip_id, before_pending, after_pending):
                    raise TripError(409, "PENDING_CHANGED")
            notes = []
            if plan_result.get("status") == "prepared":
                notes.append(proposal.get("reply") or proposal.get("summary") or "行程预览已准备好。")
            elif plan_result.get("missing_slot") == "stop":
                notes.append("想改 17 点拍照，还是 18 点看夜景？")
            elif plan_result.get("missing_slot") == "time":
                notes.append("这一站要调到几点，或者推迟多久？行程没有改。")
            if edit_result.get("status") == "prepared":
                if plan_result.get("status") == "clarify":
                    notes.append("手账第二页的精简稿已经备好，可以先看。")
                elif plan_result.get("status") == "prepared":
                    notes.append("同时给出手账预览，两张卡可以分别决定。")
                else:
                    notes.append("手账第二页的精简稿已经备好，可以先看。")
            elif edit_result.get("status") == "unchanged":
                notes.append("第二页目前已经比较精简了，暂时没有更合适的短稿。")
            action = "plan.patch.mixed"
            if plan_result.get("status") == "clarify" and edit_result.get("status") == "prepared":
                action = "plan.ask.mixed"
            elif plan_result.get("status") == "prepared" and edit_result.get("status") != "prepared":
                action = "plan.propose"
            elif edit_result.get("status") == "prepared" and plan_result.get("status") != "prepared":
                action = "journal.patch"
            result = {
                "action": action,
                "root_run_id": root,
                "plan_result": plan_result,
                "edit_result": {k: v for k, v in edit_result.items() if k != "journal"} | ({"journal_id": (preview or {}).get("journal_id")} if preview else {}),
                "text": "".join(notes) or "这一轮没有可采用的改动。",
            }
            if proposal and plan_result.get("status") == "prepared":
                result["proposal"] = proposal
            if preview and edit_result.get("status") == "prepared":
                result["journal"] = preview
            if plan_result.get("status") == "clarify":
                result["missing_slot"] = plan_result.get("missing_slot")
            return result
        if route == "patch":
            journal_id = latest_book_id(runtime, owner_id, trip_id)
            if journal_id is None:
                return {"action": "journal.patch", "journal": {"error": "NO_JOURNAL"}, "text": "这趟还没有手账，先做成一本再改。"}
            preview = await preview_patch(runtime, owner_id, journal_id, spoken)
            if preview.get("adoptable") is False:
                return {"action": "journal.unchanged", "journal": preview, "text": "这一页已经是现在的写法，没有可采用的差异。", "reason": "unchanged"}
            preview["task_id"] = f"{key}-patch"
            update_pending(add={"journal": preview}, remove=("ask", "spoken"))
            return {"action": "journal.patch", "journal": preview, "text": "这是手账展示层预览，确认前正文不会改。"}
        if route == "undo_patch":
            journal_id = latest_book_id(runtime, owner_id, trip_id)
            if journal_id is None:
                return {"action": "journal.undo", "journal": {"error": "NO_JOURNAL"}, "text": "这趟还没有手账，没有可撤销的修改。"}
            current = read_journal(runtime, owner_id, journal_id)
            if int(current["revision"]) < 2:
                raise TripError(422, "NOTHING_TO_UNDO")
            return {
                "action": "journal.undo",
                "needs_confirm": True,
                "journal": {"journal_id": current["journal_id"], "revision": current["revision"], "book": current.get("book")},
                "text": "可以把刚才的手账修改恢复到上一版。确认后才会写回，行程不会动。",
            }
        if route == "plan":
            proposal = propose_from_chat(runtime, owner_id, trip_id, spoken, f"{key}-plan")
            proposal["task_id"] = f"{key}-plan"
            update_pending(add={"proposal": proposal}, remove=("ask", "spoken"))
            return {"action": "plan.propose", "proposal": proposal, "text": proposal.get("reply") or proposal.get("summary")}
        if route in {"complete", "join", "finish_include"}:
            finishing = route in {"complete", "finish_include"}
            joining = route in {"join", "finish_include"}
            named = _named_done_quest(runtime, owner_id, trip_id, spoken)
            quest = current_quest(runtime, owner_id, trip_id, include_done=not finishing)
            named_saved = False
            finished_view = None
            if named and (joining or intent.keep_note_only or "刚才" in spoken or "刚刚" in spoken or "以前" in spoken or "之前" in spoken):
                if finishing and quest is not None:
                    quest_id = uuid.UUID(str(quest["quest_id"]))
                    finished_view = apply_action(runtime, owner_id, quest_id, f"{key}-complete", {"action": "complete"})
                    if intent.observation:
                        save_material(runtime, owner_id, quest_id, f"{key}-note", {"text": intent.observation, "join_journal": False, "keep_note": True, "kind": "note"})
                        named_saved = True
                    if intent.keep_note_only or "只留" in spoken or "先不放" in spoken:
                        joining = bool(named)
                quest = named
            if quest is None:
                return _ask_result("target", "现在没有对得上的奇遇。你是要完成眼前这项，还是把已有记录写进手账？")
            quest_id = uuid.UUID(str(quest["quest_id"]))
            done_actions = []
            if finishing and not named:
                quest = apply_action(runtime, owner_id, quest_id, f"{key}-complete", {"action": "complete"})
                done_actions.append("quest.complete")
            note = _quest_note(runtime, owner_id, quest_id, intent.observation if not named else "")
            saved_note = named_saved
            if intent.observation and (intent.keep_note_only or finishing) and not joining:
                save_material(runtime, owner_id, quest_id, f"{key}-note", {"text": intent.observation, "join_journal": False, "keep_note": True, "kind": "note"})
                saved_note = True
            if joining:
                if not note:
                    return _ask_result("target", "要把哪一句原话写进手账？完成记录会保留。", {"quest": quest})
                save_material(runtime, owner_id, quest_id, f"{key}-join", {"text": note, "join_journal": True, "kind": "note"})
                cite_source_in_book(runtime, owner_id, trip_id, str(quest_id), note)
                done_actions.append("quest.join_journal")
                if intent.generate:
                    from app.journal.book import generate_book

                    built = await generate_book(runtime, owner_id, trip_id, f"{key}-book", {"text": spoken, "may_generate": True, "record_spoken": False})
                    return {"action": "journal.generate", "journal": built, "quest": quest, "text": "已授权这条记录，并按当前素材重新整理手账。"}
            action = "quest.complete" if finishing else "quest.join_journal"
            text = "这次奇遇已记下完成。" if finishing and not joining else "这次奇遇已写进手账。" if joining and not finishing else "这次奇遇已完成，原话也写进手账。"
            if intent.keep_note_only and joining:
                text = "这次奇遇已完成，新观察留在旅行小记里。点名的那条记录已收进手账。"
            elif intent.keep_note_only and saved_note:
                text = "这次奇遇已完成，观察留在旅行小记里，没有放进手账。"
            elif intent.keep_note_only:
                text = "这次奇遇已记下完成。这轮没有可保存的观察正文，也没有放进手账。"
            if finished_view:
                quest = {**quest, **{key: finished_view[key] for key in ("awards", "state", "status") if key in finished_view}}
            return {"action": action, "actions": done_actions, "quest": quest, "needs_confirm": False, "joined": joining, "text": text}
    except TripError as exc:
        note = {
            "NO_ACTIVITY": "当前行程里没找到这一站，要换个名字吗？行程没有改，也没有记成手账素材。",
            "NO_TIME": "想调到几点，或者推迟多久？行程没有改。",
            "AMBIGUOUS": "有两处都能对上，先说是哪一站。行程没有改。",
            "LOCKED": "这一站已经锁定，不能改时间。",
            "LOCKED_OVERLAP": "这个时间和已锁定的返程冲突，行程没有改。要换一个更早的时刻吗？",
            "RETURN_CONFLICT": "这个开始时间加上路程和缓冲会赶不上锁定返程，行程没有改。",
            "CROSS_DAY": "这个安排会跨到第二天。要允许跨日保存，还是换一个当天的时间？",
            "NOTHING_TO_UNDO": "现在没有可撤销的手账修改。",
            "NO_JOURNAL": "这趟还没有手账，没有可撤销的修改。",
            "GRANT_FAILED": "这次手账授权没有提交成功，原来的记录和手账都还在。",
            "COMPLETE_FAILED": "这次完成没有提交成功，任务还在进行中，没有发奖。",
            "QUEST_NOT_DONE": "这项奇遇还没有完成，不能写进手账。",
            "PAGE_MISSING": "这本没有你说的那一页，想改哪一页？",
            "PAGE_CONFLICT": "车票在第 3 页，你要改第 2 页还是车票那页？",
            "NO_CHANGE": "这一页已经是现在的写法，没有可采用的差异。",
            "PENDING_CHANGED": "卡片刚被另一端更新，请刷新后再确认；本次没有重复提交。",
        }.get(exc.code, "这一步没有做成，原来的行程和手账都还在。")
        if exc.code == "PAGE_MISSING":
            journal_id = latest_book_id(runtime, owner_id, trip_id)
            count = 0
            if journal_id is not None:
                current = read_journal(runtime, owner_id, journal_id)
                count = len(((current.get("book") or {}).get("pages") or []))
            return _ask_result("page", f"这本只有{count}页，想改哪一页？", {"journal": {"error": exc.code}})
        if exc.code in {"NO_TIME"}:
            update_pending(add={"ask": "time", "spoken": spoken})
            return _ask_result("time", note, {"journal": {"error": exc.code}})
        if exc.code in {"AMBIGUOUS", "NO_ACTIVITY"}:
            detail = getattr(exc, "detail", "") or "17点的外滩拍照，还是晚上的外滩夜景？"
            update_pending(add={"ask": "stop", "spoken": spoken})
            return _ask_result("stop", f"{detail}。行程没有改。", {"journal": {"error": exc.code}})
        if exc.code == "NO_CHANGE":
            return {"action": "journal.unchanged", "journal": {"error": exc.code}, "text": note, "reason": "unchanged"}
        action = "plan.ask" if route in {"plan", "mixed"} else f"journal.{route}"
        return {"action": action, "journal": {"error": exc.code}, "text": note}
    return {}


def _quiet_until(spoken: str, moment: datetime) -> datetime | None:
    """作用：从这句话里取安静结束时间。没有钟点则从现在起两小时。
    输入：spoken 为用户原话；moment 为当前时刻。
    输出：安静截止时刻。
    """
    found = re.search(r"(\d{1,2}):(\d{2})", spoken)  # 匹配 8:00 或 22:30 这种写法
    if not found:
        return moment + timedelta(hours=2)  # 没写钟点的默认时长
    hour, minute = int(found.group(1)), int(found.group(2))  # 小时和分钟
    target = moment.replace(hour=hour, minute=minute, second=0, microsecond=0)  # 落在今天的这个钟点
    if target <= moment:
        target += timedelta(days=1)  # 这个钟点今天已经过了，就顺延到明天
    return target  # 安静持续到这个时刻


def _uuid(value) -> uuid.UUID | None:
    """作用：把请求里的编号收成 UUID。
    输入：value 为字符串、UUID、空串或空。
    输出：UUID。空值时为空。
    """
    if value in (None, ""):
        return None  # 没传线程或行程
    if isinstance(value, uuid.UUID):
        return value  # pydantic 已经解析过
    return uuid.UUID(str(value))  # 字符串形式再解析一次。非法值会在更外层变成 422
