"""高确定且唯一的快捷操作解析。

只有以下情况可以跳过模型：明确的前端结构化操作、目标唯一且无其他意图的简短指令、
确定性安全检查。未确认草案、pending ask、关键词或未完成任务都不能单独触发快捷路径。
返回结构化结果（动作、目标、参数、依据），而不是布尔值。
"""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

from app.services.context_manager import find_candidate_in_text, ordered_candidates

ZONE = ZoneInfo("Asia/Shanghai")

_CONFIRM_EXACT = re.compile(
    r"^(确认|确认加入|确认添加|确认吧|确认一下|好的|好吧|可以|同意|没问题|就这个|就这样|按这个来|用这个|加入|加入行程|加入草案|都加上|全加|加上这些|加上吧)[。！!，,~～\s]*$"
)
_REJECT_EXACT = re.compile(
    r"^(算了|不用了|取消了?|先不用|先不查了|不查了|不要了|不加了|先不加|不加入|不调整|不了|先这样|就这样吧|别加了?|不选这家|不选这个)[。！!，,~～\s]*$"
)
_BARE_ORDINAL = re.compile(
    r"^(?:我选|选|就选|选第|就要|要|定)?\s*第\s*([一二两三四五六七八九十\d]{1,3})\s*(?:个|家|班|趟|条|处|项|位|间|座)?\s*(?:吧|呗|了)?[。！!，,~～\s]*$"
)
_BARE_ORDINAL_ONLY = re.compile(r"^([一二两三四五六七八九十\d]{1,3})\s*(?:个|家|班|趟|条|处|项)?\s*(?:吧|呗)?[。！!，,~～\s]*$")
_SELECT_NAMED = re.compile(
    r"^(?:我选|选|就选|就要|要|定|选择)\s*[:：]?\s*(.+?)\s*(?:这趟|这个车次|这家|这个|吧|呗|了)?[。！!，,~～\s]*$"
)
_WRITE_JOURNAL_RE = re.compile(
    r"^(写入手账|写入吧|写入|确认写入手账|确认生成手账|生成正式手账|确认生成|开始生成手账|生成手账|确认写入|就按这个生成手账)[。！!，,~～\s]*$"
)
_REJECT_JOURNAL_RE = re.compile(
    r"^(先不写(?:手账)?|先不生成(?:手账)?|不写入手账|取消生成手账|先别生成手账|再改改|手账先不改)[。！!，,~～\s]*$"
)
_MORE_EXACT = re.compile(r"^(还有吗|还有么|还有没有|还有别的|还有其他的|还有哪些|还有呢|下一页|下一批|继续推荐|继续看)[。！!，,~～\s]*$")
_REFRESH_SUGGESTIONS_RE = re.compile(
    r"^(?:换一批|换一些.*|换几个|换批新的|再来一批|重新推荐|重新推荐一下)[。！!，,~～\s]*$"
)
_ADD_SUGGESTIONS_RE = re.compile(
    r"^(?:那|就|请|帮我)?(?:全部|都)?(?:加上|加进|加入|添加|放进|放到)(?:这些|这几个|推荐|它们)?(?:吧|呗)?[。！!，,~～\s]*(.*)$"
)
_SMART_ADD_SUGGESTIONS_RE = re.compile(
    r"^(?:那|就|请|帮我|麻烦)?(?:智能分配|智能安排|智能推荐|智能规划|自动安排|自动排|按你安排|你安排|都可以|都行|都安排|按推荐来?|我选的(?:那)?几个景点?|选的这几个|这几个(?:景点)?|就这些|都加上吧|全加上)[。！!，,~～\s]*$"
)
_REPLACE_WITH_SUGGESTED_RE = re.compile(
    r"^(?:就|那)?(?:换成|换为|替换成|替换为|改用|用)\s*(.+?)\s*(?:吧|呗|了)?[。！!，,~～\s]*$"
)
_OPTION_EXACT = re.compile(
    r"^(?:我选|选|就选|用|采用|按|换用|要)?\s*(?:第)?\s*([1-4一二两三四])\s*(?:个|号)?\s*(?:备选方案|备选|方案|选项)\s*(?:吧|呗|了)?[。！!，,~～\s]*$|"
    r"^(?:我选|选|就选|用|采用|换用|按)\s*第?\s*([1-4一二两三四])\s*个?\s*(?:吧|呗|了)?[。！!，,~～\s]*$"
)
_TIME_QUESTION = re.compile(
    r"(?:现在|今天|此刻|这会儿|当前).{0,6}(?:几点|几号|几月几号|星期几|周几|礼拜几|什么时间|什么日期|哪天)|(?:今天|现在)是(?:几号|星期几|周几)|(?:这|本)?周末是哪天"
)


def _cn_number(token: str) -> int | None:
    text = str(token or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    table = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if text == "十":
        return 10
    if "十" in text:
        left, right = text.split("十", 1)
        return (table.get(left, 1) if left else 1) * 10 + (table.get(right, 0) if right else 0)
    return table.get(text)


def _decision(action: str, *, target: dict | None = None, params: dict | None = None, reason: str = "") -> dict:
    return {
        "action": action,
        "target": target or {},
        "params": params or {},
        "reason": reason,
    }


def _candidate_task(ctx) -> str | None:
    tasks = ctx.tasks or {}
    active = ctx.active_task
    if active and active in tasks and ordered_candidates(tasks.get(active)):
        return active
    with_candidates = [name for name, task in tasks.items() if isinstance(task, dict) and ordered_candidates(task)]
    if len(with_candidates) == 1:
        return with_candidates[0]
    return None


def _pending_selection_task(ctx) -> str | None:
    record = ctx.pending_selection
    if not record:
        return None
    task = record.get("task")
    return str(task) if task else ctx.active_task


def _suggested_add_names(text: str, suggested: list) -> list[str] | None:
    """作用：识别“全部加入/加上A和B”这类针对待加入推荐的明确指令。
    输入：text 为用户原话；suggested 为待确认推荐列表。
    输出：需要加入的地点名列表；不是该指令或含未匹配地点时返回 None。
    """
    match = _ADD_SUGGESTIONS_RE.fullmatch(text or "")
    if not match:
        return None
    suffix = str(match.group(1) or "").strip(" 吧呗了。！!，,~～")
    names = [str(item.get("name") or "").strip() for item in suggested if isinstance(item, dict) and item.get("name")]
    if not suffix:
        return names
    from app.services.itinerary_planner import match_suggestion

    picked: list[str] = []
    for part in re.split(r"(?:以及|还有|和|及|跟|与|、|,|，)", suffix):
        token = part.strip(" 吧呗了。！!~～")
        if not token:
            continue
        hit = match_suggestion(suggested, token)
        if hit is None:
            return None  # 含有推荐列表外的地点，交回统一 Agent 处理
        name = str(hit.get("name") or "").strip()
        if name and name not in picked:
            picked.append(name)
    return picked or None


def resolve_shortcut(runtime, owner_id, spoken: str, thread_id, trip_id, *, ctx=None, direct_action: dict | None = None) -> dict | None:
    """作用：解析可跳过模型的高确定快捷操作。
    输入：runtime、owner_id、spoken、thread_id、trip_id、可选统一上下文和前端结构化操作。
    输出：结构化快捷决策字典；不属于快捷路径时返回 None（交给统一 Agent 循环）。
    """
    if ctx is None:
        from app.services.context_manager import ContextManager

        ctx = ContextManager.load(runtime, owner_id, thread_id=thread_id, trip_id=trip_id, spoken=spoken)

    # 1) 明确的前端结构化操作
    if isinstance(direct_action, dict):
        action = str(direct_action.get("action") or "").strip()
        params = direct_action.get("params") if isinstance(direct_action.get("params"), dict) else {}
        target = direct_action.get("target") if isinstance(direct_action.get("target"), dict) else {}
        if action in {"add_suggestions", "propose_suggestions", "apply_suggestions"}:
            raw_names = params.get("names") if isinstance(params.get("names"), list) else []
            names = [str(item).strip() for item in raw_names if str(item).strip()]
            if not names:
                return _decision(
                    "reply",
                    target={"kind": "plan"},
                    params={"text": "请先勾选要加入行程的推荐景点。"},
                    reason="frontend_structured_suggestions_empty",
                )
            return _decision(
                "propose_suggestions",
                target={"kind": "plan"},
                params={"names": names},
                reason="frontend_structured_suggestions",
            )
        if action in {"replace_suggestions", "replace_apply", "apply_replace_suggestions"}:
            raw_names = params.get("names") if isinstance(params.get("names"), list) else []
            names = [str(item).strip() for item in raw_names if str(item).strip()]
            if not names:
                return _decision(
                    "reply",
                    target={"kind": "plan"},
                    params={"text": "请先勾选要替换上去的推荐景点。"},
                    reason="frontend_structured_replace_empty",
                )
            out_params: dict = {"names": names}
            for field in ("target_activity_id", "target_name", "day"):
                if params.get(field) not in (None, ""):
                    out_params[field] = params.get(field)
            return _decision(
                "replace_suggestions",
                target={"kind": "plan"},
                params=out_params,
                reason="frontend_structured_replace",
            )
        if action in {"refresh_suggestions", "more_suggestions", "change_suggestions"}:
            return _decision("refresh_suggestions", target={"kind": "plan"}, reason="frontend_structured_refresh")
        if action == "confirm_suggestions":
            raw_names = params.get("names") if isinstance(params.get("names"), list) else []
            names = [str(item).strip() for item in raw_names if str(item).strip()]
            return _decision(
                "confirm_suggestions",
                target={"kind": "plan"},
                params={"names": names} if names else {},
                reason="frontend_structured_suggestions",
            )
        if action in {"reject_suggestions", "dismiss_suggestions"}:
            return _decision("reject_suggestions", target={"kind": "plan"}, reason="frontend_structured_suggestions")
        if action in {"confirm", "confirm_selection"}:
            return _decision("confirm_selection", target=target, params=params, reason="frontend_structured")
        if action in {"reject", "reject_selection"}:
            return _decision("reject_selection", target=target, params=params, reason="frontend_structured")
        if action == "cancel":
            return _decision("cancel", target=target, params=params, reason="frontend_structured")
        if action == "more":
            return _decision("more", target={"task": str(target.get("task") or params.get("task") or "")}, params=params, reason="frontend_structured")
        if action == "select":
            index = params.get("index")
            if index is None and target.get("index") is not None:
                index = target.get("index")
            return _decision(
                "select",
                target={"task": str(target.get("task") or params.get("task") or "")},
                params={"index": index, "name": str(params.get("name") or ""), "candidate_id": str(params.get("candidate_id") or "")},
                reason="frontend_structured",
            )
        if action in {"select_option", "adopt_option", "choose_option"}:
            index = params.get("index")
            if index is None and target.get("index") is not None:
                index = target.get("index")
            return _decision(
                "select_itinerary_option",
                target={"kind": "plan"},
                params={
                    "option_id": str(params.get("option_id") or target.get("option_id") or ""),
                    "index": index,
                    "kind": str(params.get("kind") or target.get("kind") or ""),
                    "adopt_option": params.get("adopt_option") if isinstance(params.get("adopt_option"), dict) else None,
                },
                reason="frontend_structured",
            )

    text = (spoken or "").strip()
    if not text:
        return None

    # 2) 待确认选择下的唯一确认/拒绝/取消短指令
    selection_task = _pending_selection_task(ctx)
    if selection_task and _CONFIRM_EXACT.fullmatch(text):
        return _decision("confirm_selection", target={"task": selection_task}, reason="pending_selection_unique")
    if selection_task and _REJECT_EXACT.fullmatch(text):
        return _decision("reject_selection", target={"task": selection_task}, reason="pending_selection_unique")

    # 2b) 已有待确认的行程提案或手账卡/预览：确认或拒绝是唯一且高确定的操作
    pending = ctx.pending or {}
    if not selection_task and pending:
        if isinstance(pending.get("proposal"), dict) and pending["proposal"].get("proposal_id"):
            if _CONFIRM_EXACT.fullmatch(text):
                return _decision("confirm_proposal", target={"kind": "plan"}, params={"proposal_id": str(pending["proposal"]["proposal_id"])}, reason="pending_proposal_unique")
            if _REJECT_EXACT.fullmatch(text):
                return _decision("reject_proposal", target={"kind": "plan"}, params={"proposal_id": str(pending["proposal"]["proposal_id"])}, reason="pending_proposal_unique")
        journal_card = pending.get("journal_card")
        if isinstance(journal_card, dict) and str(journal_card.get("status") or "") == "pending" and journal_card.get("card_id"):
            if _CONFIRM_EXACT.fullmatch(text):
                return _decision("confirm_journal_card", target={"kind": "journal"}, params={"card_id": str(journal_card["card_id"])}, reason="pending_journal_card_unique")
            if _REJECT_EXACT.fullmatch(text):
                return _decision("reject_journal_card", target={"kind": "journal"}, params={"card_id": str(journal_card["card_id"])}, reason="pending_journal_card_unique")
        material_preview = pending.get("journal_preview")
        if isinstance(material_preview, dict) and material_preview.get("moments"):
            if _WRITE_JOURNAL_RE.fullmatch(text) or _CONFIRM_EXACT.fullmatch(text):
                return _decision("confirm_journal_preview", target={"kind": "journal"}, reason="pending_journal_materials_unique")
            if _REJECT_JOURNAL_RE.fullmatch(text) or _REJECT_EXACT.fullmatch(text):
                return _decision("reject_journal_preview", target={"kind": "journal"}, reason="pending_journal_materials_unique")
        journal_preview = pending.get("journal")
        if isinstance(journal_preview, dict) and journal_preview.get("journal_id"):
            if _CONFIRM_EXACT.fullmatch(text):
                return _decision("confirm_journal", target={"kind": "journal"}, params={"journal_id": str(journal_preview["journal_id"])}, reason="pending_journal_preview_unique")
            if _REJECT_EXACT.fullmatch(text):
                return _decision("reject_journal", target={"kind": "journal"}, params={"journal_id": str(journal_preview["journal_id"])}, reason="pending_journal_preview_unique")
        suggested = pending.get("suggested")
        if isinstance(suggested, list) and suggested:
            replace_target = pending.get("replace_target") if isinstance(pending.get("replace_target"), dict) else None
            if _CONFIRM_EXACT.fullmatch(text):
                return _decision("confirm_suggestions", target={"kind": "plan"}, reason="pending_suggestions_unique")
            if _REJECT_EXACT.fullmatch(text):
                return _decision("reject_suggestions", target={"kind": "plan"}, reason="pending_suggestions_unique")
            if ctx.trip_id and _REFRESH_SUGGESTIONS_RE.fullmatch(text):
                return _decision("refresh_suggestions", target={"kind": "plan"}, reason="pending_suggestions_refresh")
            add_names = _suggested_add_names(text, suggested)
            if add_names:
                if replace_target:
                    return _decision(
                        "replace_suggestions",
                        target={"kind": "plan"},
                        params={"names": add_names},
                        reason="pending_replace_suggestions",
                    )
                return _decision(
                    "propose_suggestions",
                    target={"kind": "plan"},
                    params={"names": add_names},
                    reason="pending_suggestions_add",
                )
            if not replace_target and _SMART_ADD_SUGGESTIONS_RE.fullmatch(text):
                all_names = [str(item.get("name") or "").strip() for item in suggested if isinstance(item, dict) and str(item.get("name") or "").strip()]
                if all_names:
                    return _decision(
                        "propose_suggestions",
                        target={"kind": "plan"},
                        params={"names": all_names},
                        reason="pending_suggestions_smart_add",
                    )
            if not replace_target:
                from app.services.itinerary_planner import match_suggestion

                bare_name = text.strip(" 吧呗了。！!，,~～")
                if len(bare_name) <= 24:
                    hit = match_suggestion(suggested, bare_name)
                    name = str(hit.get("name") or "").strip() if isinstance(hit, dict) else ""
                    if name:
                        return _decision(
                            "propose_suggestions",
                            target={"kind": "plan"},
                            params={"names": [name]},
                            reason="pending_suggestion_name",
                        )
            if replace_target:
                swap_match = _REPLACE_WITH_SUGGESTED_RE.fullmatch(text)
                if swap_match:
                    from app.services.itinerary_planner import match_suggestion

                    hit = match_suggestion(suggested, str(swap_match.group(1) or "").strip())
                    if hit is not None:
                        name = str(hit.get("name") or "").strip()
                        if name:
                            return _decision(
                                "replace_suggestions",
                                target={"kind": "plan"},
                                params={"names": [name]},
                                reason="pending_replace_suggestions",
                            )

    # 2c) 已有待选行程备选方案：明确选择方案序号
    options_packet = pending.get("itinerary_options") if isinstance(pending.get("itinerary_options"), dict) else {}
    if options_packet.get("options"):
        option_match = _OPTION_EXACT.fullmatch(text)
        if option_match:
            token = option_match.group(1) or option_match.group(2) or ""
            index = _cn_number(token)
            if index is not None and index >= 1:
                return _decision(
                    "select_itinerary_option",
                    target={"kind": "plan"},
                    params={"index": index, "option_id": "", "kind": ""},
                    reason="pending_itinerary_option_unique",
                )

    # 2c0) 明确记账/查账指令：直接走记账服务，避免被模型误判为加入手账
    if ctx.trip_id and not selection_task:
        from app.services.expenses import parse_expense_request

        expense_parsed = parse_expense_request(text)
        if expense_parsed is not None:
            if expense_parsed.get("action") == "add":
                return _decision("record_expense", target={"kind": "expense"}, params=expense_parsed, reason="expense_add_direct")
            if expense_parsed.get("action") == "summary":
                return _decision("expense_summary", target={"kind": "expense"}, reason="expense_summary_direct")

    # 2c1) 删除手账某一页：明确命令直接改书稿，不走模型
    if ctx.trip_id and not selection_task:
        from app.journal.pages import has_deletable_page, is_delete_page_request

        if is_delete_page_request(text) and has_deletable_page(runtime, owner_id, str(ctx.trip_id), text):
            return _decision("delete_journal_page", target={"kind": "journal"}, params={"text": text}, reason="journal_delete_page_direct")

    # 2c2) 把记录/图片/文案加入现有手账：明确命令直接追加到最近一本手账，不走模型
    if ctx.trip_id and not selection_task:
        from app.journal.attach import has_addable_target, is_add_to_journal_request, is_bare_moment_selection

        pending_block = ctx.pending or {}
        journal_card_pending = isinstance(pending_block.get("journal_card"), dict) and str(pending_block["journal_card"].get("status") or "") == "pending"
        patch_pending = isinstance(pending_block.get("journal"), dict) and bool(pending_block.get("journal"))
        wants_add = is_add_to_journal_request(text) or is_bare_moment_selection(text)
        if not journal_card_pending and not patch_pending and wants_add and has_addable_target(runtime, owner_id, str(ctx.trip_id), text, ctx.thread_id):
            return _decision("add_moments_to_journal", target={"kind": "journal"}, params={"text": text}, reason="journal_add_direct")

    # 2d) 把行程里的某个活动换掉，或直接指定换成另一个地点
    if ctx.trip_id and ctx.activities:
        from app.services.trip_chat import _find_activity_in_list, parse_replace_request

        replace_request = parse_replace_request(text)
        if replace_request:
            target = _find_activity_in_list(
                ctx.activities,
                target_name=str(replace_request.get("target") or ""),
                day=replace_request.get("day"),
            )
            if target is not None:
                base_params = {
                    "target_activity_id": str(target.get("id") or ""),
                    "target_name": str(target.get("name") or ""),
                    "day": replace_request.get("day"),
                }
                if replace_request.get("kind") == "replace":
                    base_params["names"] = [str(replace_request.get("replacement") or "")]
                    return _decision(
                        "replace_suggestions",
                        target={"kind": "plan"},
                        params=base_params,
                        reason="replace_activity_explicit",
                    )
                return _decision(
                    "suggest_replacements",
                    target={"kind": "plan"},
                    params=base_params,
                    reason="replace_activity_recommend",
                )

    # 3) 目标唯一且无其他意图的简短候选指令
    task_name = _candidate_task(ctx)
    if task_name and not selection_task:
        found = _BARE_ORDINAL.fullmatch(text)
        only = _BARE_ORDINAL_ONLY.fullmatch(text)
        token = found.group(1) if found else (only.group(1) if only else "")
        if token:
            index = _cn_number(token)
            if index is not None and index >= 1:
                return _decision("select", target={"task": task_name}, params={"index": index}, reason="unique_short_select")
        task = ctx.task(task_name) or {}
        named = _SELECT_NAMED.fullmatch(text)
        if named or len(text) <= 24:
            candidate, _err = find_candidate_in_text(task, named.group(1) if named else text)
            if candidate is not None:
                # 只有明确的“我选X/选X/就选X”或短文本恰好是候选号/名称时才直接选择，避免把问句当选择。
                return _decision(
                    "select",
                    target={"task": task_name},
                    params={
                        "name": str(candidate.get("train_no") or candidate.get("name") or candidate.get("hotel_name") or candidate.get("hotelName") or ""),
                        "candidate_id": str(candidate.get("candidate_id") or ""),
                    },
                    reason="unique_short_select",
                )
        if _MORE_EXACT.fullmatch(text):
            task = ctx.task(task_name) or {}
            displayed = set(str(item) for item in (task.get("displayed_ids") or []))
            remaining = [item for item in ordered_candidates(task) if str(item.get("candidate_id")) not in displayed]
            if remaining:
                return _decision("more", target={"task": task_name}, reason="unique_short_more")

    # 4) 确定性安全检查：询问当前日期时间且没有行程上下文
    if trip_id is None and _TIME_QUESTION.search(text):
        from app.services.trip_drafts import time_context

        clock = getattr(runtime, "clock", None)
        moment = clock() if callable(clock) else datetime.now(ZONE)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=ZONE)
        return _decision("reply", target={"kind": "time"}, params={"text": time_context(moment)}, reason="deterministic_time_check")

    return None
