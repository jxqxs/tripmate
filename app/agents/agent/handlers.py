"""统一 Agent 工具执行器。

每个处理器只接收已通过 Pydantic 校验的结构化参数，并调用与规则入口共用的
业务服务。归属、候选绑定、版本、价格有效期和正式写入都在服务端完成。
"""
from __future__ import annotations

import re
import uuid

from app.services.action_resolver import (
    execute_more_structured,
    execute_nearby_structured,
    execute_refine_structured,
    execute_select_structured,
)
from app.agents.planner.itinerary_check import summarize_context as _summarize_itinerary_context
from app.services.context_manager import ContextManager, ordered_candidates
from app.services.pending_cards import read_pending
from app.services.trip_drafts import _activity, _find_dates, _normalize_place


def _ok(action: str, text: str, *, payload: dict | None = None, model_result: dict | None = None, **extra) -> dict:
    result = {
        "ok": True,
        "status": extra.pop("status", "ok"),
        "action": action,
        "text": text,
        "payload": payload or {},
        "model_result": model_result if model_result is not None else {"status": "ok", "text": text},
    }
    result.update(extra)
    return result


def _clarify(action: str, text: str, *, payload: dict | None = None, ask: str = "", **extra) -> dict:
    result = _ok(action, text, payload=payload, model_result={"status": "needs_clarification", "ask": ask, "text": text}, status="needs_clarification")
    if ask:
        result["ask"] = ask
    result.update(extra)
    return result


def _error(code: str, text: str, *, payload: dict | None = None) -> dict:
    return {
        "ok": False,
        "status": "error",
        "action": "chat",
        "text": text,
        "payload": payload or {},
        "model_result": {"status": "error", "error": code, "text": text},
    }


def _task_name(ctx, task: str | None) -> str | None:
    return task or ctx.active_task


def _candidate_view(task_name: str | None, task: dict | None, *, limit: int | None = None) -> list[dict]:
    items = ordered_candidates(task)
    if limit is not None:
        items = items[: max(0, int(limit))]
    rows = []
    for index, item in enumerate(items, start=1):
        data = dict(item)
        row = {
            "index": index,
            "candidate_id": str(data.get("candidate_id") or ""),
        }
        if task_name == "train_search":
            row.update(
                {
                    "train_no": data.get("train_no"),
                    "from_station": data.get("from_station"),
                    "to_station": data.get("to_station"),
                    "depart_at": data.get("depart_at"),
                    "arrive_at": data.get("arrive_at"),
                    "lowest_price_fen": data.get("lowest_price_fen"),
                }
            )
        elif task_name == "hotel_search":
            row.update(
                {
                    "name": data.get("name") or data.get("hotel_name"),
                    "hotel_id": data.get("hotel_id"),
                    "nights": data.get("nights"),
                    "total_fen": data.get("total_fen"),
                    "start_price_fen": data.get("start_price_fen"),
                }
            )
        else:
            row.update(
                {
                    "name": data.get("name"),
                    "reason": data.get("reason") or data.get("address"),
                    "origin_distance_m": data.get("origin_distance_m"),
                    "start": data.get("start"),
                    "end": data.get("end"),
                }
            )
        rows.append(row)
    return rows


def _expense_context(runtime, ctx) -> dict | None:
    """作用：给模型提供当前行程的预算/消费摘要，便于判断是否要调用记账工具。
    输入：runtime、上下文。
    输出：精简账单摘要；没有行程时为空。
    """
    if not ctx.trip_id:
        return None
    try:
        from app.services.expenses import expense_summary

        summary = expense_summary(runtime, ctx.owner_id, uuid.UUID(str(ctx.trip_id)))
        return {
            "budget_fen": summary.get("budget_fen"),
            "planned_fen": summary.get("planned_fen"),
            "spent_fen": summary.get("spent_fen"),
            "remaining_fen": summary.get("remaining_fen"),
            "recent": [
                {"expense_id": item.get("expense_id"), "title": item.get("title"), "amount_fen": item.get("amount_fen"), "category": item.get("category")}
                for item in (summary.get("items") or [])[-5:]
            ],
        }
    except Exception:
        return None


def context_snapshot(runtime, ctx) -> dict:
    """作用：整理给模型看的统一上下文，不包含身份凭据或其他用户数据。"""
    tasks_view: dict[str, dict] = {}
    for name in ("train_search", "hotel_search", "nearby_search"):
        task = ctx.task(name)
        if not task:
            continue
        conditions = dict(task.get("conditions") or {})
        params = conditions.get("params") if isinstance(conditions.get("params"), dict) else {}
        tasks_view[name] = {
            "query_id": task.get("query_id"),
            "conditions": {
                **{k: params.get(k) for k in ("departureCityName", "arrivalCityName", "departureDate", "cityName", "checkIn", "checkOut") if params.get(k)},
                **{k: conditions.get(k) for k in ("city", "center", "radius_m", "category", "sort") if conditions.get(k) not in (None, "")},
            },
            "candidate_count": len(ordered_candidates(task)),
            "displayed_count": len(task.get("displayed_ids") or []),
            "candidates": _candidate_view(name, task, limit=6),
            "pending_ask": task.get("pending_ask") or "",
            "valid_until": task.get("valid_until") or "",
        }
    pending_selection = ctx.pending_selection or {}
    suggested_rows = []
    for item in (ctx.pending.get("suggested") or []):
        if not isinstance(item, dict) or not item.get("name"):
            continue
        row = {key: item.get(key) for key in ("name", "place", "day", "start", "end", "reason") if item.get(key) not in (None, "")}
        suggested_rows.append(row)
    replace_target_view = None
    if isinstance(ctx.pending.get("replace_target"), dict) and ctx.pending["replace_target"].get("name"):
        replace_target_view = {
            key: ctx.pending["replace_target"].get(key)
            for key in ("activity_id", "name", "day", "start", "end")
            if ctx.pending["replace_target"].get(key) not in (None, "")
        }
    options_packet = ctx.pending.get("itinerary_options") if isinstance(ctx.pending.get("itinerary_options"), dict) else {}
    options_view = None
    if options_packet.get("options"):
        options_view = {
            "summary": options_packet.get("summary") or "",
            "base_revision": options_packet.get("base_revision"),
            "options": [
                {
                    "option_id": item.get("option_id"),
                    "kind": item.get("kind"),
                    "summary": item.get("summary"),
                }
                for item in (options_packet.get("options") or [])
                if isinstance(item, dict)
            ],
        }
    stored_arrangement = ctx.pending.get("itinerary_arrangement") if isinstance(ctx.pending.get("itinerary_arrangement"), dict) else None
    arrangement_view = None
    if stored_arrangement and int(stored_arrangement.get("base_revision") or -1) == int(ctx.revision or 0):
        arrangement_view = {
            "base_revision": stored_arrangement.get("base_revision"),
            "add_names": stored_arrangement.get("add_names") or [],
            "remove_names": stored_arrangement.get("remove_names") or [],
            "source": stored_arrangement.get("source") or "",
            "pinned_day": stored_arrangement.get("pinned_day"),
            "times": stored_arrangement.get("times") if isinstance(stored_arrangement.get("times"), dict) else {},
        }
    pending_view = {
        "selection": {
            "task": pending_selection.get("task"),
            "summary": pending_selection.get("summary"),
            "candidate": {
                key: (pending_selection.get("candidate") or {}).get(key)
                for key in ("candidate_id", "train_no", "name", "from_station", "to_station", "depart_at", "arrive_at", "total_fen", "start_price_fen")
                if (pending_selection.get("candidate") or {}).get(key) is not None
            },
        }
        if pending_selection
        else None,
        "train_ask": ctx.pending.get("train_ask") or "",
        "hotel_ask": ctx.pending.get("hotel_ask") or "",
        "amap_ask": ctx.pending.get("amap_ask") or "",
        "train_draft": ctx.pending.get("train") if isinstance(ctx.pending.get("train"), dict) else None,
        "hotel_draft": ctx.pending.get("hotel") if isinstance(ctx.pending.get("hotel"), dict) else None,
        "proposal": {
            "proposal_id": (ctx.pending.get("proposal") or {}).get("proposal_id"),
            "summary": (ctx.pending.get("proposal") or {}).get("summary"),
            "base_revision": (ctx.pending.get("proposal") or {}).get("base_revision"),
        }
        if isinstance(ctx.pending.get("proposal"), dict) and ctx.pending["proposal"].get("proposal_id")
        else None,
        "suggested": suggested_rows,
        "replace_target": replace_target_view,
        "itinerary_options": options_view,
        "itinerary_arrangement": arrangement_view,
    }
    return {
        "scope": ctx.scope,
        "trip": {
            "trip_id": ctx.trip_id,
            "city": ctx.city,
            "dates": ctx.dates,
            "days": ctx.days,
            "party_size": ctx.party_size,
            "budget_fen": ctx.budget_fen,
            "revision": ctx.revision,
            "activities": [
                {"id": item.get("id"), "name": item.get("name"), "day": item.get("day"), "start": item.get("start"), "end": item.get("end"), "locked": bool(item.get("locked"))}
                for item in ctx.activities
            ],
        },
        "has_draft": bool(ctx.draft),
        "draft": {
            "draft_id": (ctx.draft or {}).get("draft_id"),
            "city": (ctx.draft or {}).get("city"),
            "dates": (ctx.draft or {}).get("dates") or [],
            "activities": [
                {"name": item.get("name"), "day": item.get("day"), "start": item.get("start"), "end": item.get("end")}
                for item in ((ctx.draft or {}).get("activities") or [])
                if isinstance(item, dict)
            ],
        }
        if ctx.draft
        else None,
        "active_task": ctx.active_task,
        "tasks": tasks_view,
        "pending": pending_view,
        "preferences": {
            key: {"value": (item or {}).get("value"), "scope": (item or {}).get("scope"), "version": (item or {}).get("version")}
            for key, item in (ctx.preferences or {}).items()
        },
        "itinerary_check": _summarize_itinerary_context(ctx),
        "expense": _expense_context(runtime, ctx),
    }


def _h_get_trip_context(runtime, ctx, args, key, spoken):
    snapshot = context_snapshot(runtime, ctx)
    return _ok("", "", model_result={"status": "ok", "context": snapshot})


def _h_get_itinerary(runtime, ctx, args, key, spoken):
    snapshot = context_snapshot(runtime, ctx)
    return _ok(
        "",
        "",
        model_result={
            "status": "ok",
            "trip": snapshot["trip"],
            "draft": snapshot["draft"] if args.get("include_draft", True) else None,
        },
    )


def _h_search_trains(runtime, ctx, args, key, spoken):
    from app.agents.companion.service import now_of
    from app.services.train_chat import _clear_train_pending, _plan_default_date, _save_train_pending, execute_train_search

    owner_id = ctx.owner_id
    today = now_of(runtime).date()
    pending_key = ctx.pending_key
    pending = read_pending(runtime, owner_id, pending_key) if pending_key else {}
    saved = pending.get("train") if isinstance(pending.get("train"), dict) else {}
    origin = str(args.get("origin") or saved.get("from") or "").strip()
    dest = str(args.get("destination") or saved.get("to") or "").strip()
    date_text = str(args.get("date") or saved.get("date") or "").strip()
    date = ""
    if date_text:
        parsed = _find_dates(date_text, today)
        if parsed:
            date = parsed[0]
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_text):
            date = date_text
    plan_city = str(ctx.city or "").strip()
    if plan_city and origin and not dest and _normalize_place(origin) != _normalize_place(plan_city):
        dest = plan_city  # 草案或正式行程已有目的地时默认继承
    if not date:
        date = _plan_default_date(ctx.plan_snapshot(), today)
    if not origin or not dest or not date:
        missing = "from" if not origin else "to" if not dest else "date"
        train = {"from": origin, "to": dest, "date": date}
        if pending_key and pending is not None:
            _save_train_pending(runtime, owner_id, pending_key, pending, train, missing)
        if missing == "from":
            text = f"从哪座城市出发去{dest or '目的地'}？告诉我就好，例如“从上海出发”。"
        elif missing == "to":
            text = f"从{origin}出发，要到哪座城市？"
        else:
            text = f"{origin}到{dest}哪一天出发？可以说“明天”或“12月29日”。"
        return _clarify("train.ask", text, payload={"train": train}, ask=f"ask:train_{missing}", missing_slot=missing)
    if pending_key and pending:
        _clear_train_pending(runtime, owner_id, pending_key, pending)
    env = execute_train_search(runtime, owner_id, ctx, key, origin=origin, dest=dest, date=date)
    model_result = {
        "status": (env.get("train") or {}).get("status") or "ok",
        "from": origin,
        "to": dest,
        "date": date,
        "items": _candidate_view("train_search", ctx.task("train_search"), limit=6),
        "text": env.get("text") or "",
    }
    return _ok(env.get("action") or "train.query", env.get("text") or "", payload={"train": env.get("train") or {}}, model_result=model_result)


def _h_search_hotels(runtime, ctx, args, key, spoken):
    from app.agents.companion.service import now_of
    from app.services.hotel_chat import _clear_hotel_pending, _save_hotel_pending, _shift_iso, execute_hotel_search

    owner_id = ctx.owner_id
    today = now_of(runtime).date()
    pending_key = ctx.pending_key
    pending = read_pending(runtime, owner_id, pending_key) if pending_key else {}
    saved = pending.get("hotel") if isinstance(pending.get("hotel"), dict) else {}
    city = str(args.get("city") or saved.get("city") or ctx.city or "").strip()
    check_in_text = str(args.get("check_in") or saved.get("check_in") or "").strip()
    check_out_text = str(args.get("check_out") or saved.get("check_out") or "").strip()
    check_in = ""
    check_out = ""
    if check_in_text:
        found = _find_dates(check_in_text, today)
        check_in = found[0] if found else (check_in_text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", check_in_text) else "")
    if check_out_text:
        found = _find_dates(check_out_text, today)
        check_out = found[0] if found else (check_out_text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", check_out_text) else "")
    plan_dates = [item for item in ctx.dates if item >= today.isoformat()]
    if not check_in and plan_dates:
        check_in = plan_dates[0]
    if check_in and not check_out:
        nights = args.get("nights")
        if nights:
            check_out = _shift_iso(check_in, int(nights))
        elif len(plan_dates) >= 2:
            check_out = plan_dates[1]
        else:
            check_out = _shift_iso(check_in, 1)
    if not city or not check_in or not check_out:
        missing = "city" if not city else "check_in" if not check_in else "check_out"
        hotel = {"city": city, "check_in": check_in, "check_out": check_out}
        if pending_key and pending is not None:
            _save_hotel_pending(runtime, owner_id, pending_key, pending, hotel, missing)
        if missing == "city":
            text = "想查哪座城市的酒店？也可以直接说“查一下常州的酒店”。"
        elif missing == "check_in":
            text = f"{city}哪一天入住、住几晚？可以说“12月29日入住，住两晚”。"
        else:
            text = f"{city}住到哪一天退房？说一下退房日期，或者说“住两晚”。"
        return _clarify("hotel.ask", text, payload={"hotel": hotel}, ask=f"ask:hotel_{missing}", missing_slot=missing)
    env = execute_hotel_search(
        runtime,
        owner_id,
        ctx,
        key,
        city=city,
        check_in=check_in,
        check_out=check_out,
        keyword=str(args.get("keyword") or ""),
    )
    items = [item for item in ((env.get("hotel") or {}).get("items") or []) if isinstance(item, dict)]
    if pending_key and pending is not None:
        hotel_state = {**saved, "city": city, "check_in": check_in, "check_out": check_out, "options": items[:6]}
        hotel_state.pop("hotel_id", None)
        hotel_state.pop("hotel_name", None)
        _save_hotel_pending(runtime, owner_id, pending_key, pending, hotel_state, "")
    model_result = {
        "status": (env.get("hotel") or {}).get("status") or "ok",
        "city": city,
        "checkIn": check_in,
        "checkOut": check_out,
        "items": _candidate_view("hotel_search", ctx.task("hotel_search"), limit=6),
        "text": env.get("text") or "",
    }
    return _ok(env.get("action") or "hotel.query", env.get("text") or "", payload={"hotel": env.get("hotel") or {}}, model_result=model_result)


def _h_search_nearby(runtime, ctx, args, key, spoken):
    previous = ctx.task("nearby_search")
    base = (previous or {}).get("conditions") or {}
    center = str(args.get("center") or base.get("center") or "").strip()
    radius = args.get("radius_m") if args.get("radius_m") is not None else base.get("radius_m")
    category = str(args.get("category") or base.get("category") or "").strip()
    interests = list(args.get("interests") or base.get("interests") or [])
    result = execute_nearby_structured(
        runtime,
        ctx,
        spoken,
        key,
        center=center,
        radius_m=int(radius) if radius else None,
        category=category,
        city=str(args.get("city") or ""),
        interests=interests,
        day=args.get("day"),
    )
    replace_activity = str(args.get("replace_activity") or "").strip()
    if replace_activity and ctx.trip_id and result.get("suggestions"):
        from app.services.trip_chat import _replace_target_info, _save_suggestions, normalize_replace_suggestions

        target = _plan_find_activity([item for item in ctx.activities if isinstance(item, dict)], replace_activity)
        if target is not None:
            info = _replace_target_info(target)
            rows = normalize_replace_suggestions([dict(item) for item in result.get("suggestions") or []], info)
            if rows:
                _save_suggestions(runtime, ctx.owner_id, uuid.UUID(str(ctx.trip_id)), rows, replace_target=info)
                result = dict(result)
                result["suggestions"] = rows
                result["replace_target"] = info
                names_text = "、".join(str(item.get("name") or "") for item in rows)
                result["text"] = (
                    f"想替换第{info['day']}天的「{info['name']}」，先给你找了这些备选：{names_text}。"
                    "勾选想换上的地点，点“替换所选”会先生成改动预览，确认后才会写进正式行程。"
                )
    payload = {}
    for field in ("suggestions", "replace_target", "nearby", "plan_days"):
        if result.get(field) is not None:
            payload[field] = result[field]
    if result.get("ask"):
        payload["ask"] = result["ask"]
    task = ctx.task("nearby_search")
    view = _candidate_view("nearby_search", task, limit=6)
    model_result = {
        "status": "needs_clarification" if result.get("action") == "nearby.ask" else "ok",
        "ask": result.get("ask") or "",
        "conditions": (task or {}).get("conditions") or {},
        "items": view,
        "text": result.get("text") or "",
    }
    return _ok(
        result.get("action") or "nearby.recommend",
        result.get("text") or "",
        payload=payload,
        model_result=model_result,
        status="needs_clarification" if result.get("action") == "nearby.ask" else "ok",
    )


def _h_get_task_candidates(runtime, ctx, args, key, spoken):
    task_name = _task_name(ctx, args.get("task"))
    task = ctx.task(task_name)
    if not task:
        return _clarify("ask", "现在还没有可选的查询结果，先查一下火车、酒店或附近的推荐。", ask="ask:candidates")
    page_size = int(args.get("page_size") or 6)
    rows = _candidate_view(task_name, task, limit=page_size)
    return _ok(
        "",
        "",
        model_result={
            "status": "ok",
            "task": task_name,
            "query_id": task.get("query_id"),
            "total": len(ordered_candidates(task)),
            "displayed": len(task.get("displayed_ids") or []),
            "items": rows,
            "text": "",
        },
    )


def _h_select_candidate(runtime, ctx, args, key, spoken):
    task_name = _task_name(ctx, args.get("task"))
    result = execute_select_structured(
        runtime,
        ctx,
        spoken,
        key,
        task_name=task_name,
        index=args.get("index"),
        name=str(args.get("name") or ""),
        candidate_id=str(args.get("candidate_id") or ""),
    )
    payload = {
        field: result[field]
        for field in ("proposal", "needs_confirm", "suggestions", "trip_draft")
        if result.get(field) is not None
    }
    model_result = {
        "status": "proposed" if result.get("action") == "plan.propose" else "ok",
        "action": result.get("action"),
        "text": result.get("text") or "",
    }
    if result.get("proposal"):
        model_result["proposal"] = {
            "proposal_id": result["proposal"].get("proposal_id"),
            "summary": result["proposal"].get("summary"),
            "needs_confirm": True,
        }
    return _ok(
        result.get("action") or "chat",
        result.get("text") or "",
        payload=payload,
        model_result=model_result,
        status="needs_clarification" if result.get("action") == "ask" else "ok",
    )


def _h_refine_search(runtime, ctx, args, key, spoken):
    task_name = _task_name(ctx, args.get("task"))
    filters = {}
    if args.get("sort"):
        filters["sort"] = str(args["sort"])
    if args.get("radius_m") is not None:
        filters["radius_m"] = int(args["radius_m"])
    if args.get("category"):
        filters["category"] = str(args["category"])
    if args.get("center"):
        filters["center"] = str(args["center"])
    if args.get("keyword"):
        filters["keyword"] = str(args["keyword"])
    result = execute_refine_structured(runtime, ctx, spoken, key, task_name=task_name, filters=filters)
    payload = {}
    for field in ("suggestions", "replace_target", "nearby", "train", "hotel", "ask", "plan_days"):
        if result.get(field) is not None:
            payload[field] = result[field]
    task = ctx.task(task_name)
    model_result = {
        "status": "needs_clarification" if result.get("action") in {"nearby.ask", "ask"} else "ok",
        "ask": result.get("ask") or "",
        "conditions": (task or {}).get("conditions") or {},
        "items": _candidate_view(task_name, task, limit=6),
        "text": result.get("text") or "",
    }
    return _ok(
        result.get("action") or "chat",
        result.get("text") or "",
        payload=payload,
        model_result=model_result,
        status="needs_clarification" if result.get("action") in {"nearby.ask", "ask"} else "ok",
    )


def _h_get_more_results(runtime, ctx, args, key, spoken):
    task_name = _task_name(ctx, args.get("task"))
    result = execute_more_structured(runtime, ctx, key, task_name=task_name)
    payload = {}
    for field in ("suggestions", "replace_target", "nearby", "train", "hotel"):
        if result.get(field) is not None:
            payload[field] = result[field]
    task = ctx.task(task_name)
    model_result = {
        "status": "ok",
        "task": task_name or "",
        "items": _candidate_view(task_name, task, limit=6),
        "text": result.get("text") or "",
    }
    return _ok(result.get("action") or "chat", result.get("text") or "", payload=payload, model_result=model_result)


def _plan_find_activity(activities: list[dict], value: str) -> dict | None:
    value = str(value or "").strip()
    if not value:
        return None
    exact = [
        item
        for item in activities
        if str(item.get("id") or "") == value or str(item.get("name") or "") == value
    ]
    unique_exact = {str(item.get("id") or id(item)): item for item in exact}
    if len(unique_exact) == 1:
        return next(iter(unique_exact.values()))
    if len(unique_exact) > 1:
        return None  # 同名活动必须由用户指明具体是哪一项
    matches = []
    for item in activities:
        name = str(item.get("name") or "")
        if name and (value in name or name in value):
            matches.append(item)
    return matches[0] if len(matches) == 1 else None


def _plan_clock_end(start: str, duration_minutes: int) -> int | None:
    match = re.fullmatch(r"((?:[01]\d|2[0-3])):([0-5]\d)", str(start or ""))
    if not match or type(duration_minutes) is not int or duration_minutes <= 0:
        return None
    return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + duration_minutes * 60


def _h_check_itinerary_conflicts(runtime, ctx, args, key, spoken):
    from app.agents.planner.itinerary_check import apply_goal_to_plan, describe_result

    trip_uuid = None
    plan = None
    if ctx.trip_id and ctx.plan_record is not None:
        plan = (ctx.plan_record or {}).get("plan")
        try:
            trip_uuid = uuid.UUID(str(ctx.trip_id))
        except ValueError:
            trip_uuid = None
    elif isinstance(ctx.draft, dict) and ctx.draft.get("activities"):
        draft_acts = [item for item in (ctx.draft.get("activities") or []) if isinstance(item, dict)]
        max_draft_day = max([int(item.get("day") or 1) for item in draft_acts] or [1])
        plan = {
            "city": ctx.draft.get("city") or ctx.city or "",
            "dates": ctx.draft.get("dates") or [],
            "days": ctx.draft.get("days") or max_draft_day,
            "activities": draft_acts,
        }
    if not isinstance(plan, dict) or not plan:
        return _clarify("itinerary.check", "还没有可检查的行程，请先创建行程或补充草案。", ask="ask:itinerary")

    sim = args.get("simulate") if isinstance(args.get("simulate"), dict) else {}
    action = str(sim.get("action") or args.get("action") or "check")
    policy = str(sim.get("policy") or args.get("policy") or "strict")
    goal: dict = {"policy": policy}
    day_filter = int(args["day"]) if args.get("day") is not None else None
    if sim.get("day") is not None and day_filter is None:
        day_filter = int(sim["day"])
    acts = [item for item in (plan.get("activities") or []) if isinstance(item, dict)]
    names = [str(item).strip() for item in (args.get("activity_names") or []) if str(item).strip()]
    raw_target = str(
        sim.get("activity_id")
        or args.get("activity_id")
        or sim.get("target")
        or sim.get("activity_name")
        or (names[0] if names else "")
        or ""
    ).strip()
    hit = _plan_find_activity(acts, raw_target)
    target_id = str(hit.get("id") or "") if hit else raw_target

    if action == "add":
        name = str(sim.get("activity_name") or sim.get("target") or (names[0] if names else "") or sim.get("activity_id") or "").strip()
        start = str(sim.get("start") or args.get("start") or "").strip()
        end = str(sim.get("end") or args.get("end") or "").strip()
        duration = sim.get("duration_min")
        if duration is None:
            duration = sim.get("duration_minutes")
        if duration is None:
            duration = args.get("duration_minutes")
        day_value = sim.get("day") if sim.get("day") is not None else args.get("day")
        act = {
            "id": f"check-{uuid.uuid4().hex[:8]}",
            "name": name or "新增活动",
            "place": name or "",
            "day": day_value,
            "start": start,
            "end": end,
            "status": "planned",
            "locked": False,
            "reservation": False,
            "cost_slot": None,
        }
        if duration is not None:
            act["duration_min"] = duration
        place_ref = str(sim.get("ref") or args.get("ref") or "").strip()
        if place_ref:
            act["ref"] = place_ref
        goal["add_activities"] = [act]
        after_id = str(sim.get("after_activity_id") or args.get("after_activity_id") or "").strip()
        after_hit = _plan_find_activity(acts, after_id)
        if after_hit:
            after_id = str(after_hit.get("id") or after_id)
        if after_id:
            goal["insert_after"] = after_id
        if day_filter is None and day_value is not None:
            try:
                day_filter = int(day_value)
            except (TypeError, ValueError):
                day_filter = None
    elif action == "remove":
        goal["remove_activity_ids"] = [target_id] if target_id else []
    elif action == "reschedule":
        goal["reschedule"] = {
            "activity_id": target_id,
            "start": str(sim.get("start") or args.get("start") or "").strip(),
        }
    elif action == "resize":
        duration = sim.get("duration_min")
        if duration is None:
            duration = sim.get("duration_minutes")
        if duration is None:
            duration = args.get("duration_minutes")
        goal["resize"] = {
            "activity_id": target_id,
            "duration_min": duration,
            "end": str(sim.get("end") or args.get("end") or "").strip(),
        }
    elif action == "shift_after":
        delta = sim.get("delta_min")
        if delta is None:
            delta = sim.get("delta_minutes")
        if delta is None:
            delta = args.get("delta_minutes")
        goal["shift_after"] = {"activity_id": target_id, "delta_min": delta}
    elif action != "check":
        goal["action"] = action

    cache = getattr(ctx, "_leg_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        ctx._leg_cache = cache
    policy_arg = goal.get("policy") if action != "check" else policy
    result = apply_goal_to_plan(
        runtime,
        ctx.owner_id,
        trip_uuid,
        plan,
        goal,
        policy=str(policy_arg or policy),
        day_filter=day_filter,
        leg_cache=cache,
        evidence_key=key,
    )
    ctx._itinerary_evidence = {**result, "revision": ctx.revision or 0}
    text = describe_result(result)
    payload = {
        "check": result,
        "verdict": result.get("verdict"),
        "policy": result.get("policy"),
        "conflicts": result.get("conflicts") or [],
        "unverified_edges": result.get("unverified_edges") or [],
        "options": result.get("options") or [],
        "affected": result.get("affected") or [],
        "changes": result.get("changes") or [],
        "read_only": True,
    }
    model_result = {
        "status": "ok",
        "action": "itinerary.check",
        "verdict": result.get("verdict"),
        "policy": result.get("policy"),
        "conflicts": result.get("conflicts") or [],
        "unverified_edges": result.get("unverified_edges") or [],
        "options": result.get("options") or [],
        "affected": result.get("affected") or [],
        "text": text,
    }
    return _ok("itinerary.check", text, payload=payload, model_result=model_result)


_TRAIN_NO_RE = re.compile(r"^(?:[GDCKTZLSY]|[A-Z]{1,2})\d{1,5}(?:次)?$", re.IGNORECASE)


def _is_transport_or_lodging_name(ctx, value: str) -> str:
    """识别被误当成景点提交的车次/住宿名称。返回 '' 或原因标签：train / lodging。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if _TRAIN_NO_RE.fullmatch(text) or "次列车" in text:
        return "train"
    for task_name, fields in (
        ("train_search", ("train_no", "name")),
        ("hotel_search", ("name", "hotel_name", "hotelName")),
    ):
        task = ctx.task(task_name) if hasattr(ctx, "task") else None
        for item in (task or {}).get("candidates") or []:
            if not isinstance(item, dict):
                continue
            for field in fields:
                known = str(item.get(field) or "").strip()
                if known and (text == known or (len(known) >= 3 and (known in text or text in known))):
                    return "train" if task_name == "train_search" else "lodging"
    return ""


def _reject_non_place_text(name: str, kind: str) -> str:
    label = "火车车次" if kind == "train" else "酒店/住宿"
    return (
        f"「{name}」是{label}，不是可智能重排的景点。"
        "车次或酒店请先用 select_candidate 从查询结果中选择，再回复“确认”加入行程；"
        "arrange_itinerary 只处理景点。"
    )


def _arrangement_days_summary(arrangement: dict, extra_names: dict[str, str] | None = None) -> str:
    times = arrangement.get("times") if isinstance(arrangement.get("times"), dict) else {}
    adds = arrangement.get("adds") if isinstance(arrangement.get("adds"), list) else []
    names = dict(extra_names or {})
    for item in adds:
        if isinstance(item, dict) and item.get("id"):
            names[str(item.get("id"))] = str(item.get("name") or item.get("id"))
    by_day: dict[int, list[tuple[str, str, str]]] = {}
    for act_id, value in times.items():
        if not isinstance(value, dict):
            continue
        day = int(value.get("day") or 1)
        label = names.get(str(act_id), str(act_id))
        by_day.setdefault(day, []).append((str(value.get("start") or ""), str(value.get("end") or ""), label))
    parts = []
    for day in sorted(by_day):
        rows = sorted(by_day[day], key=lambda row: row[0])
        parts.append(f"第{day}天：" + "；".join(f"{start}-{end} {label}" for start, end, label in rows))
    return "；".join(parts)


async def _h_arrange_itinerary(runtime, ctx, args, key, spoken):
    """只读智能重排工具：补全坐标与两两通行耗时矩阵，返回建议的日期与起止时间。"""
    from app.agents.planner.replan import arrange_after_change

    if not ctx.trip_id or ctx.plan_record is None:
        return _clarify("itinerary.arrange", "智能重排工具用于已有正式行程；当前还在草案阶段，可以直接勾选推荐景点加入。", ask="ask:itinerary")
    plan = (ctx.plan_record or {}).get("plan") or {}
    activities = [item for item in (plan.get("activities") or []) if isinstance(item, dict) and item.get("status") != "cancelled"]
    existing_names = {str(item.get("name") or "").strip() for item in activities if str(item.get("name") or "").strip()}
    add_names: list[str] = []
    for raw in args.get("add_activity_names") or []:
        name = str(raw or "").strip()
        if not name or name in add_names or name in existing_names:
            continue
        kind = _is_transport_or_lodging_name(ctx, name)
        if kind:
            return _error("NOT_A_PLACE", _reject_non_place_text(name, kind))
        add_names.append(name)
    remove_ids: list[str] = []
    remove_names: list[str] = []
    missing: list[str] = []
    for raw in args.get("remove_activity_names") or []:
        name = str(raw or "").strip()
        if not name:
            continue
        hit = _plan_find_activity(activities, name)
        if hit is None:
            missing.append(name)
            continue
        if hit.get("locked") or hit.get("reservation") or str(hit.get("status") or "") == "visited":
            return _error("LOCKED", f"「{hit.get('name')}」已锁定、预约或已到访，不能移除。")
        if str(hit.get("kind") or "").strip().lower() in {"train", "lodging", "hotel", "stay", "accommodation"} or str(hit.get("kind") or "").strip().lower() == "return":
            return _error("FIXED_ACTIVITY", f"「{hit.get('name')}」是固定交通/住宿/返程项，不能当成景点重排移除；如需调整请在行程中单独取消或改期。")
        rid = str(hit.get("id") or "")
        if rid and rid not in remove_ids:
            remove_ids.append(rid)
            remove_names.append(str(hit.get("name") or rid))
    if missing:
        return _clarify("itinerary.arrange", f"没找到要移除的活动「{missing[0]}」，请说出准确的活动名称。", ask="ask:itinerary")
    duration = int(args.get("duration_minutes") or 90)
    start_text = str(args.get("start") or "").strip()
    explicit_day = args.get("day")
    add_acts: list[dict] = []
    city = str(ctx.city or "").strip()
    for idx, name in enumerate(add_names):
        row = {
            "id": f"arr-{uuid.uuid4().hex[:8]}",
            "name": name,
            "place": name,
            "kind": "visit",
            "status": "planned",
            "locked": False,
            "reservation": False,
            "duration_min": duration,
        }
        if explicit_day is not None:
            row["day"] = int(explicit_day)
        if start_text:
            row["start"] = start_text
        try:
            resolved = _resolve_place(runtime, ctx, name=name, ref="", city=city, key=f"{key}-arr-{idx}")
        except Exception:
            resolved = None
        if isinstance(resolved, dict):
            if resolved.get("location"):
                row["location"] = str(resolved["location"])
            if resolved.get("ref"):
                row["ref"] = str(resolved["ref"])
            if resolved.get("name"):
                row["place"] = str(resolved["name"])
        add_acts.append(row)
    hint = str(spoken or args.get("note") or "")
    try:
        arrangement = await arrange_after_change(
            runtime,
            ctx.owner_id,
            plan,
            trip_id=uuid.UUID(str(ctx.trip_id)),
            adds=add_acts,
            remove_ids=remove_ids,
            key=f"{key}-arrange-tool",
            hint=hint,
            requested_day=int(explicit_day) if explicit_day is not None else None,
        )
    except Exception as exc:
        return _error("ARRANGE_FAILED", f"智能重排没有完成（{type(exc).__name__}），原行程未变。")
    stored = {
        "base_revision": int(ctx.revision or 0),
        "add_names": list(add_names),
        "remove_ids": list(remove_ids),
        "remove_names": list(remove_names),
        "source": str(arrangement.get("source") or ""),
        "times": arrangement.get("times") or {},
        "adds": arrangement.get("adds") or [],
        "pinned_day": arrangement.get("pinned_day"),
        "infeasible": bool(arrangement.get("infeasible")),
    }
    ctx._itinerary_arrangement = stored
    if ctx.pending_key:
        try:
            from app.services.pending_cards import merge_pending

            before = read_pending(runtime, ctx.owner_id, ctx.pending_key) or {}
            after = dict(before)
            after["itinerary_arrangement"] = stored
            merge_pending(runtime, ctx.owner_id, ctx.pending_key, before, after)
        except Exception:
            pass
    name_by_id = {str(item.get("id") or ""): str(item.get("name") or "") for item in activities}
    summary = _arrangement_days_summary(arrangement, name_by_id)
    source_label = "模型按坐标与通行耗时排序" if arrangement.get("source") == "model" else "路线耗时排期兜底"
    text = f"已完成智能重排（{source_label}）：{summary}。" if summary else "已完成智能重排。"
    if arrangement.get("infeasible"):
        text += "部分活动在现有约束下排期较紧，请确认后再生成提案。"
    else:
        text += "请用 preview_itinerary_change 生成待确认提案。"
    return _ok(
        "",
        text,
        model_result={
            "status": "arranged",
            "action": "itinerary.arranged",
            "text": text,
            "source": arrangement.get("source"),
            "pinned_day": arrangement.get("pinned_day"),
            "infeasible": bool(arrangement.get("infeasible")),
            "times": arrangement.get("times") or {},
            "adds": arrangement.get("adds") or [],
            "matrix": arrangement.get("matrix") or {},
            "coords": arrangement.get("coords") or {},
            "next_step": "调用 preview_itinerary_change（action=add/batch，policy=reflow）生成待确认提案；不要询问用户第几天，除非用户明确指定。",
        },
    )


async def _h_preview_itinerary_change(runtime, ctx, args, key, spoken):
    if not ctx.trip_id or ctx.plan_record is None:
        return _clarify("ask", "当前还在草案阶段，还没有正式行程版本可以生成改稿提案。", ask="ask:itinerary")
    from app.agents.planner.service import create_proposal
    from app.services.trip_chat import _store_proposal
    from app.services.trips import TripError

    action = str(args.get("action") or "")
    policy = str(args.get("policy") or "strict")
    from app.agents.planner.replan import KEEP_OTHERS_RE, extract_explicit_day

    auto_replan = str(getattr(runtime, "profile", "fixture")) == "live" or callable(getattr(runtime, "replan_model", None))
    keep_others = bool(KEEP_OTHERS_RE.search(str(spoken or "")))
    if auto_replan and not keep_others and action in {"add", "remove", "batch"}:
        # 增删景点默认智能重排整个活动集合，不再因为旧时间槽固定而直接冲突。
        policy = "reflow"
    if keep_others:
        policy = "strict"  # 用户明确要求不动后续时，服务端兜底禁止自动联动
    goal: dict = {"keep_locks": True, "policy": policy}
    activities = [item for item in ctx.activities if isinstance(item, dict)]
    names = [str(item).strip() for item in (args.get("activity_names") or []) if str(item).strip()]
    if action in {"add", "replace"}:
        for name in names:
            kind = _is_transport_or_lodging_name(ctx, name)
            if kind:
                return _error("NOT_A_PLACE", _reject_non_place_text(name, kind))
    elif action == "batch":
        for spec in args.get("batch_changes") or []:
            if not isinstance(spec, dict):
                continue
            for raw_name in spec.get("activity_names") or []:
                name = str(raw_name or "").strip()
                kind = _is_transport_or_lodging_name(ctx, name)
                if kind:
                    return _error("NOT_A_PLACE", _reject_non_place_text(name, kind))
    target_id = str(args.get("activity_id") or "").strip()

    def find_activity(value: str) -> dict | None:
        return _plan_find_activity(activities, value)

    summary = ""
    if action == "adopt_option":
        from app.services.trip_chat import adopt_itinerary_option

        try:
            adopted = adopt_itinerary_option(
                runtime,
                ctx.owner_id,
                uuid.UUID(str(ctx.trip_id)),
                key,
                option_id=str(args.get("option_id") or ""),
                index=args.get("option_index"),
                kind=str(args.get("option_kind") or ""),
                adopt_option=args.get("adopt_option") if isinstance(args.get("adopt_option"), dict) else None,
            )
        except TripError as exc:
            mapping = {
                "OPTION_EXPIRED": "备选方案卡已经过期，请重新检查行程或预览冲突后再选。",
                "VERSION_CONFLICT": "行程已有新版本，备选方案卡不能直接采用，请重新检查后再选。",
                "OPTION_NOT_FOUND": "没找到这个备选方案，请重新检查行程或按编号再选一次。",
                "BAD_OPTION": "这个备选方案信息不完整，不能直接采用。",
            }
            return _error(exc.code or "ERROR", mapping.get(exc.code, "这次采纳备选方案没有成功，行程保持原样。"))
        if adopted.get("proposal"):
            return _ok(
                "plan.propose",
                str(adopted.get("text") or ""),
                payload={
                    "proposal": adopted["proposal"],
                    "needs_confirm": True,
                    "check": adopted.get("timing") or {},
                    "changes": adopted.get("changes") or [],
                },
                model_result={
                    "status": "proposed",
                    "action": "plan.propose",
                    "needs_confirm": True,
                    "proposal": adopted["proposal"],
                    "text": str(adopted.get("text") or ""),
                },
                needs_confirm=True,
            )
        return _error(
            "REJECTED",
            str(adopted.get("text") or "采纳这个备选方案后仍不能通过行程检查，行程保持原样。"),
            payload={"options": adopted.get("options") or [], "needs_confirm": False},
        )
    if action == "replace":
        from app.services.trip_chat import replace_suggestions

        target_value = str(args.get("replace_activity") or target_id or "").strip()
        replacement_names = [str(item).strip() for item in (args.get("replace_with") or []) if str(item).strip()]
        if not replacement_names:
            replacement_names = names[:4]
        if not ctx.trip_id:
            return _clarify("ask", "当前还没有正式行程，不能替换活动。", ask="ask:itinerary")
        if not target_value or not replacement_names:
            return _clarify("ask", "想替换哪个活动，换成哪个地点？", ask="ask:itinerary")
        try:
            res = replace_suggestions(
                runtime,
                ctx.owner_id,
                uuid.UUID(str(ctx.trip_id)),
                key,
                names=replacement_names,
                target_name=target_value,
                day=args.get("day"),
                confirm=False,
            )
        except TripError as exc:
            return _error(exc.code or "ERROR", "这次替换没有提交成功，行程保持原样。")
        res_payload = {k: v for k, v in res.items() if k not in {"action", "text"}}
        if res.get("action") == "plan.propose":
            return _ok(
                "plan.propose",
                str(res.get("text") or "已生成待确认提案。"),
                payload=res_payload,
                model_result={
                    "status": "proposed",
                    "action": "plan.propose",
                    "needs_confirm": True,
                    "text": str(res.get("text") or ""),
                    "proposal": res.get("proposal"),
                    "verdict": "timing_ok",
                    "options": res.get("options") or [],
                },
                needs_confirm=True,
            )
        return _error(
            "REJECTED",
            str(res.get("text") or "这次替换没有提交成功，行程保持原样。"),
            payload=res_payload,
        )
    if action == "batch":
        batch_changes = args.get("batch_changes") or []
        if not batch_changes:
            return _error("INVALID_INPUT", "批量修改至少要包含一项变更。")
        actions: list[dict] = []
        added_ids: set[str] = set()
        for spec in batch_changes:
            if not isinstance(spec, dict):
                return _error("INVALID_INPUT", "批量修改项格式不正确。")
            kind = str(spec.get("action") or "").strip().lower()
            names_value = spec.get("activity_names") or []
            spec_names = [str(item).strip() for item in names_value if str(item).strip()]
            if kind == "add":
                if not spec_names:
                    return _clarify("ask", "批量修改里的新增活动需要说明地点名称。", ask="ask:itinerary")
                day_value = spec.get("day")
                start_value = str(spec.get("start") or "").strip()
                duration_value = spec.get("duration_minutes", spec.get("duration_min"))
                end_value = str(spec.get("end") or "").strip()
                if auto_replan and not keep_others:
                    explicit_day = extract_explicit_day(str(spoken or ""), int(ctx.days or len(ctx.dates or []) or 30))
                    if explicit_day is not None:
                        day_value = explicit_day
                    if day_value is None:
                        day_value = 1
                    if not start_value:
                        start_value = "09:30"
                    if duration_value is None and not end_value:
                        duration_value = 90
                    if end_value and duration_value is None and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end_value):
                        start_min = int(start_value[:2]) * 60 + int(start_value[3:])
                        end_min = int(end_value[:2]) * 60 + int(end_value[3:])
                        duration_value = max(15, end_min - start_min)
                    spec = {**spec, "day": day_value, "start": start_value, "duration_minutes": duration_value}
                if day_value is None or not start_value or (duration_value is None and not end_value):
                    return _clarify("ask", "新增活动还需要：日期、开始时间、停留时长（或结束时间）。", ask="ask:itinerary")
                if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start_value):
                    return _clarify("ask", "新增活动的开始时间请用 HH:MM。", ask="ask:time")
                after_id = str(spec.get("after_activity_id") or "").strip()
                after_hit = find_activity(after_id) if after_id else None
                if after_id and after_hit is None and after_id not in added_ids:
                    return _error("TARGET_NOT_FOUND", f"没找到要插在后面的活动「{after_id}」，原行程未变。")
                last_new_id = ""
                for name in spec_names[:4]:
                    new_id = f"agent-{uuid.uuid4().hex[:8]}"
                    raw_act = _activity(new_id, name, name, int(day_value), start_value, aliases=[], locked=False)
                    if duration_value is not None:
                        raw_act["duration_min"] = int(duration_value)
                    if end_value:
                        raw_act["end"] = end_value
                    if spec.get("ref"):
                        raw_act["ref"] = str(spec.get("ref") or "")
                    action_spec = {"action": "add", "activity": raw_act}
                    resolved_after = last_new_id or (str(after_hit.get("id") or after_id) if (after_hit is not None or after_id in added_ids) else "")
                    if resolved_after:
                        action_spec["after_activity_id"] = resolved_after
                    actions.append(action_spec)
                    added_ids.add(new_id)
                    last_new_id = new_id
                continue
            if kind not in {"remove", "reschedule", "resize", "shift_after"}:
                return _error("INVALID_INPUT", f"不支持的批量变更动作：{kind or '未知'}。")
            candidates = [str(spec.get("activity_id") or "").strip()] + spec_names
            hit = None
            raw_target = ""
            for candidate in candidates:
                if candidate:
                    raw_target = candidate
                    hit = find_activity(candidate)
                    if hit is not None:
                        break
            if hit is None:
                return _error("TARGET_NOT_FOUND", f"行程里没有找到活动「{raw_target or '未指定'}」，原行程未变。")
            target_act_id = str(hit.get("id") or "")
            if kind == "remove":
                actions.append({"action": "remove", "activity_id": target_act_id})
            elif kind == "reschedule":
                actions.append({
                    "action": "reschedule",
                    "activity_id": target_act_id,
                    "start": spec.get("start"),
                    "day": spec.get("day"),
                })
            elif kind == "resize":
                actions.append({
                    "action": "resize",
                    "activity_id": target_act_id,
                    "duration_min": spec.get("duration_min", spec.get("duration_minutes")),
                    "end": spec.get("end"),
                })
            else:
                actions.append({
                    "action": "shift_after",
                    "activity_id": target_act_id,
                    "delta_min": spec.get("delta_min", spec.get("delta_minutes")),
                })
        goal["policy"] = policy
        goal["actions"] = actions
        summary = f"批量调整 {len(actions)} 项行程"
    elif action == "add":
        if not names:
            return _clarify("ask", "想加入哪些地点？", ask="ask:itinerary")
        day_value = int(args.get("day") or 1)
        if auto_replan and not keep_others:
            explicit_day = extract_explicit_day(str(spoken or ""), int(ctx.days or len(ctx.dates or []) or 30))
            if explicit_day is not None:
                day_value = explicit_day
            elif args.get("day") is None:
                day_value = 1  # 占位，后续由重排器按地理位置和松紧智能分配到最合适的日期
        start = str(args.get("start") or "").strip()
        end = str(args.get("end") or "").strip()
        duration = args.get("duration_minutes")
        if start and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start):
            return _clarify("ask", "新增活动的开始时间请用 HH:MM。", ask="ask:time")
        if duration is not None:
            try:
                duration = int(duration)
            except (TypeError, ValueError):
                return _error("INVALID_INPUT", "停留时长必须是分钟数。")
            if duration <= 0:
                return _error("INVALID_INPUT", "停留时长必须大于 0 分钟。")
            if not start:
                start = "09:30"
            end_s = _plan_clock_end(start, duration)
            if end_s is None:
                return _error("INVALID_INPUT", "停留时长必须大于 0 分钟。")
            if end:
                if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end):
                    return _error("INVALID_INPUT", "结束时间请用 HH:MM。")
                given_end = int(end[:2]) * 3600 + int(end[3:]) * 60
                if given_end != end_s:
                    return _error("INVALID_INPUT", "给出的结束时间与停留时长不一致，请只保留一种或改成一致。")
        elif end:
            if not start:
                start = "09:30"
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end):
                return _error("INVALID_INPUT", "结束时间请用 HH:MM。")
            start_s = int(start[:2]) * 3600 + int(start[3:]) * 60
            end_s = int(end[:2]) * 3600 + int(end[3:]) * 60
            if end_s <= start_s:
                return _error("INVALID_INPUT", "新增活动的结束时间必须晚于开始时间。")
        else:
            if not (
                str(getattr(runtime, "profile", "fixture")) == "live"
                or callable(getattr(runtime, "replan_model", None))
            ):
                return _clarify(
                    "ask",
                    "新增活动还需要：日期、开始时间、停留时长（或结束时间）。",
                    ask="ask:itinerary",
                    payload={"missing": ["duration_minutes"]},
                )
            # 没给结束时间或时长时按常规停留时长补全，再交给模型统一重排，避免因字段不齐直接失败。
            if not start:
                start = "09:30"
            duration = 90
            end_s = _plan_clock_end(start, duration)
            if end_s is None:
                return _error("INVALID_INPUT", "停留时长必须大于 0 分钟。")
        if end_s >= 24 * 3600:
            return _error("CROSS_DAY_UNSUPPORTED", "新增活动跨到第二天，当前暂不支持，原行程未变。")
        end_clock = f"{end_s // 3600:02}:{(end_s // 60) % 60:02}"
        rows = []
        place_ref = str(args.get("ref") or "").strip()
        for name in names[:8]:
            act_id = f"agent-{uuid.uuid4().hex[:8]}"
            act = _activity(act_id, name, name, day_value, start, aliases=[], locked=False)
            act["end"] = end_clock
            act["duration_min"] = max(1, (end_s - (int(start[:2]) * 3600 + int(start[3:]) * 60)) // 60)
            if place_ref:
                act["ref"] = place_ref
            rows.append(act)
        after_id = str(args.get("after_activity_id") or "").strip()
        after_hit = find_activity(after_id) if after_id else None
        if after_hit:
            goal["insert_after"] = str(after_hit.get("id") or after_id)
        elif after_id:
            return _error("TARGET_NOT_FOUND", f"没找到要插在后面的活动「{after_id}」，原行程未变。")
        goal["add_activities"] = rows
        summary = "加入 " + "、".join(names[:8]) + f"（第{day_value}天）"
    elif action == "remove":
        ids = []
        for value in names + ([target_id] if target_id else []):
            hit = find_activity(value)
            if hit and str(hit.get("id") or "") not in ids:
                if hit.get("locked"):
                    return _error("LOCKED", f"「{hit.get('name')}」已锁定，行程未变。")
                ids.append(str(hit.get("id") or ""))
        if not ids:
            return _clarify("ask", "没找到要取消的那个活动，请说出活动名称。", ask="ask:itinerary")
        goal["remove_activity_ids"] = ids
        summary = "取消 " + "、".join(names or [target_id])
    elif action in {"reschedule", "resize", "shift_after"}:
        value = target_id or (names[0] if names else "")
        hit = find_activity(value)
        if hit is None:
            verb = {"reschedule": "改期", "resize": "调整时长", "shift_after": "整段平移"}[action]
            return _clarify("ask", f"没找到要{verb}的那个活动，请说出活动名称。", ask="ask:itinerary")
        if hit.get("locked") or hit.get("reservation") or str(hit.get("status") or "") == "visited":
            return _error("LOCKED", f"「{hit.get('name')}」已锁定或已预约，行程未变。")
        target_day = args.get("day")
        if action != "reschedule" and target_day is not None and int(target_day) != int(hit.get("day") or 1):
            return _error("CROSS_DAY_UNSUPPORTED", "跨天移动或平移当前暂不支持，原行程未变。")
        if action == "reschedule":
            start = str(args.get("start") or "").strip()
            if not start and target_day is not None:
                start = str(hit.get("start") or "").strip()
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start):
                return _clarify("ask", f"想把「{hit.get('name')}」改到几点？请给出 HH:MM。", ask="ask:time")
            goal["reschedule"] = {"activity_id": str(hit.get("id") or ""), "start": start}
            if target_day is not None:
                goal["reschedule"]["day"] = int(target_day)
            summary = f"把「{hit.get('name')}」改到第{int(target_day or hit.get('day') or 1)}天 {start}"
        elif action == "resize":
            duration = args.get("duration_minutes")
            end = str(args.get("end") or "").strip()
            if duration is None and not end:
                return _clarify("ask", f"想把「{hit.get('name')}」停留多久？请给出分钟数。", ask="ask:duration")
            if duration is not None and end:
                start = str(hit.get("start") or "")
                expected = _plan_clock_end(start, int(duration))
                if expected is None or end != f"{expected // 3600:02}:{(expected // 60) % 60:02}":
                    return _error("INVALID_INPUT", "给出的结束时间与停留时长不一致。")
            goal["resize"] = {"activity_id": str(hit.get("id") or ""), "duration_min": duration, "end": end}
            summary = f"把「{hit.get('name')}」时长调整为 {duration if duration is not None else end}"
        else:
            if policy == "reflow":
                return _error("INCOMPATIBLE_POLICY", "shift_after 是明确的整段平移，不能与 reflow 同时使用。")
            delta = args.get("delta_minutes")
            if delta is None:
                return _clarify("ask", f"想把「{hit.get('name')}」起整段推迟或提前多少分钟？", ask="ask:time")
            if int(delta) == 0:
                return _error("INVALID_INPUT", "平移分钟数不能为 0。")
            goal["shift_after"] = {"activity_id": str(hit.get("id") or ""), "delta_min": int(delta)}
            direction = "推迟" if int(delta) > 0 else "提前"
            summary = f"从「{hit.get('name')}」起整段{direction} {abs(int(delta))} 分钟"
    else:
        return _error("INVALID_INPUT", "不支持的行程变更动作。")

    # 增删景点后交给模型按更新后的活动集合重排时间；用户明确要求“其他别动/不要顺延”时保持原样校验。
    if auto_replan and not keep_others:
        try:
            from app.agents.planner.replan import apply_arrangement_to_goal, arrange_after_change

            batch_adds: list[dict] = []
            batch_removed: list[str] = []
            has_explicit_time_op = False
            for spec in (goal.get("actions") or []) if isinstance(goal.get("actions"), list) else []:
                if not isinstance(spec, dict):
                    continue
                kind = str(spec.get("action") or "").strip().lower()
                if kind == "add":
                    act_row = spec.get("activity") if isinstance(spec.get("activity"), dict) else {}
                    if act_row:
                        batch_adds.append(act_row)
                elif kind == "remove":
                    rid = str(spec.get("activity_id") or "").strip()
                    if rid:
                        batch_removed.append(rid)
                elif kind in {"reschedule", "resize", "shift_after"}:
                    has_explicit_time_op = True
            adds_for_plan = list(goal.get("add_activities") or []) + batch_adds
            removes_for_plan = list(goal.get("remove_activity_ids") or []) + batch_removed
            if (adds_for_plan or removes_for_plan) and not has_explicit_time_op:
                stored = getattr(ctx, "_itinerary_arrangement", None)
                pending_now = {}
                if not isinstance(stored, dict) and ctx.pending_key:
                    try:
                        pending_now = read_pending(runtime, ctx.owner_id, ctx.pending_key) or {}
                    except Exception:
                        pending_now = {}
                    if isinstance(pending_now.get("itinerary_arrangement"), dict):
                        stored = pending_now["itinerary_arrangement"]
                arrangement = None
                if isinstance(stored, dict):
                    add_names_set = {str(item.get("name") or "").strip() for item in adds_for_plan if isinstance(item, dict)}
                    remove_ids_set = {str(item) for item in removes_for_plan if str(item)}
                    stored_names = {str(item) for item in (stored.get("add_names") or []) if str(item)}
                    stored_removes = {str(item) for item in (stored.get("remove_ids") or []) if str(item)}
                    if (
                        int(stored.get("base_revision") or -1) == int(ctx.revision or 0)
                        and stored_names == add_names_set
                        and stored_removes == remove_ids_set
                        and isinstance(stored.get("times"), dict)
                        and stored.get("times")
                    ):
                        stored_adds = [item for item in (stored.get("adds") or []) if isinstance(item, dict)]
                        by_name = {str(item.get("name") or "").strip(): item for item in stored_adds if str(item.get("name") or "").strip()}
                        for item in adds_for_plan:
                            if not isinstance(item, dict):
                                continue
                            saved = by_name.get(str(item.get("name") or "").strip())
                            if not saved:
                                continue
                            for carry in ("ref", "poi_ref", "place_ref", "location", "address"):
                                if saved.get(carry) and not item.get(carry):
                                    item[carry] = saved[carry]
                        arrangement = {
                            "times": stored.get("times"),
                            "adds": stored_adds,
                            "source": stored.get("source") or "arranged",
                        }
                if arrangement is None:
                    current_plan = {
                        "city": ctx.city,
                        "dates": list(ctx.dates or []),
                        "days": ctx.days or len(ctx.dates or []) or 1,
                        "activities": activities,
                    }
                    arrangement = await arrange_after_change(
                        runtime,
                        ctx.owner_id,
                        current_plan,
                        trip_id=uuid.UUID(str(ctx.trip_id)),
                        adds=adds_for_plan,
                        remove_ids=removes_for_plan,
                        key=f"{key}-arrange",
                        hint=str(spoken or ""),
                    )
                removed_set = {str(item) for item in removes_for_plan}
                kept_activities = [item for item in activities if str(item.get("id") or "") not in removed_set]
                goal = apply_arrangement_to_goal(goal, kept_activities, adds_for_plan, arrangement)
                ctx._itinerary_arrangement = None
                if ctx.pending_key:
                    try:
                        from app.services.pending_cards import merge_pending

                        before_clear = read_pending(runtime, ctx.owner_id, ctx.pending_key) or {}
                        if "itinerary_arrangement" in before_clear:
                            after_clear = {key_name: value for key_name, value in before_clear.items() if key_name != "itinerary_arrangement"}
                            merge_pending(runtime, ctx.owner_id, ctx.pending_key, before_clear, after_clear)
                    except Exception:
                        pass
        except Exception:
            pass

    cache = getattr(ctx, "_leg_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        ctx._leg_cache = cache
    try:
        created = create_proposal(
            runtime,
            ctx.owner_id,
            uuid.UUID(str(ctx.trip_id)),
            f"{key}-agent-plan",
            {"base_revision": int(ctx.revision or 0), "goal": goal},
            evidence_cache=cache,
        )
    except TripError as exc:
        if exc.code in {"VERSION_CONFLICT", "PRECONDITION", "PROPOSAL_EXPIRED", "PROPOSAL_CLOSED", "PREVIEW_MISMATCH", "EVIDENCE_EXPIRED", "EVIDENCE_REFRESHED"}:
            return _error(exc.code, "行程已有新版本或提案已失效，请刷新后重新说明。")
        return _error(exc.code or "ERROR", "这次的行程变更没有提交成功，行程保持原样。")
    if created.get("status") != "needs_confirmation":
        timing = created.get("timing") if isinstance(created.get("timing"), dict) else {}
        reasons = created.get("reasons") or []
        conflicts = list(timing.get("conflicts") or []) + list(timing.get("input_errors") or [])
        details = [str(item.get("message") or item.get("code")) for item in conflicts if isinstance(item, dict)]
        detail_text = "；".join(details[:3]) if details else "、".join(str(item) for item in reasons) if reasons else "行程校验未通过"
        options = timing.get("options") or []
        if options and getattr(ctx, "pending_key", None) is not None and ctx.trip_id:
            from app.services.pending_cards import merge_pending, read_pending

            before = read_pending(runtime, ctx.owner_id, ctx.pending_key) or {}
            after = dict(before)
            after["itinerary_options"] = {
                "option_set_id": str(uuid.uuid4()),
                "summary": summary or "行程备选方案",
                "base_revision": int(ctx.revision or 0),
                "goal": goal,
                "options": options,
            }
            after.pop("ask", None)
            after.pop("spoken", None)
            merge_pending(runtime, ctx.owner_id, ctx.pending_key, before, after)
        option_text = "；".join(str(item.get("summary")) for item in options if item.get("summary"))
        input_errors = [item for item in (timing.get("input_errors") or []) if isinstance(item, dict)]
        if input_errors:
            text = f"要完成这次行程调整，我还需要你确认一下：{detail_text}。你可以直接补充，或告诉我“按智能分配”让我自动安排。"
            payload = {"check": timing, "reasons": reasons, "options": options, "missing_slot": "itinerary", "needs_confirm": False}
            result = _clarify("ask", text, ask="ask:itinerary")
            result["model_result"].update({"verdict": timing.get("verdict") or "needs_input", "policy": timing.get("policy") or policy, "text": text})
            return result
        text = f"我试着把这次改动和现有行程一起重排，但暂时没能排开：{detail_text}。"
        if option_text:
            text += f"可选方案：{option_text}。"
        if not options:
            text += "你可以告诉我可以调整哪一天或哪些活动，我再重新排一版待确认方案。"
        payload = {"check": timing, "reasons": reasons, "options": options, "needs_confirm": False}
        result = _error("REJECTED", text, payload=payload)
        result["model_result"].update(
            {
                "verdict": timing.get("verdict") or "blocked",
                "policy": timing.get("policy") or policy,
                "conflicts": timing.get("conflicts") or [],
                "unverified_edges": timing.get("unverified_edges") or [],
                "options": options,
                "text": text,
            }
        )
        return result
    try:
        proposal = _store_proposal(runtime, ctx.owner_id, ctx.trip_id, created, summary)
    except TripError as exc:
        return _error(exc.code or "ERROR", "提案没有保存成功，行程保持原样。")
    timing = created.get("timing") if isinstance(created.get("timing"), dict) else {}
    changes = (created.get("diff") or {}).get("changes") or []
    ctx._itinerary_evidence = {**timing, "revision": ctx.revision or 0}
    extra = ""
    reflowed = [item for item in changes if item.get("change") in {"reflow", "shift_after", "resize", "reschedule"}]
    if reflowed:
        extra = "；联动调整：" + "、".join(
            f"{item.get('name')} {item.get('after', {}).get('start') or ''}→{item.get('after', {}).get('end') or ''}"
            for item in reflowed
            if isinstance(item.get("after"), dict)
        )
    text = f"已生成待确认提案：{summary}{extra}。确认前正式行程不变，回复“确认”后生效。"
    return _ok(
        "plan.propose",
        text,
        payload={"proposal": proposal, "needs_confirm": True, "check": timing, "changes": changes},
        model_result={
            "status": "proposed",
            "action": "plan.propose",
            "summary": summary,
            "needs_confirm": True,
            "text": text,
            "verdict": timing.get("verdict") or "timing_ok",
            "policy": timing.get("policy") or policy,
            "changes": changes,
            "options": timing.get("options") or [],
        },
        needs_confirm=True,
    )


async def _h_preview_journal_change(runtime, ctx, args, key, spoken):
    """作用：手账变更适配器。只生成预览或待确认卡片，不直接写正式手账或授权素材。"""
    if not ctx.trip_id:
        return _clarify("journal.preview", "手账属于正式行程，先创建或进入一趟旅行再处理手账。", ask="ask:journal_trip")
    from app.journal.book import latest_book_id, preview_patch
    from app.journal.moments import recall_moments
    from app.services.pending_cards import merge_pending, read_pending
    from app.services.trips import TripError

    trip_uuid = uuid.UUID(str(ctx.trip_id))
    action = str(args.get("action") or "preview")
    if action == "include":
        from app.journal.attach import add_moments_from_chat, is_add_to_journal_request

        source_ids = [str(item).strip() for item in (args.get("source_ids") or []) if str(item).strip()]
        text_in = str(args.get("text") or spoken or "").strip()
        moment_ids = bool(source_ids) and all(re.fullmatch(r"m\d+", sid, re.I) for sid in source_ids)
        if moment_ids or (not source_ids and is_add_to_journal_request(text_in)):
            added = await add_moments_from_chat(
                runtime,
                ctx.owner_id,
                trip_uuid,
                text_in,
                key,
                thread_id=ctx.thread_id,
                source_ids=source_ids or None,
            )
            if added.get("journal") is None:
                return _error("NOT_FOUND", str(added.get("text") or "还没有可以加入手账的记录。"))
            return _ok(
                "journal.generate",
                str(added.get("text") or "已加入现有手账。"),
                payload={"journal": added["journal"]},
                model_result={"status": "ok", "action": "journal.generate", "journal": added["journal"], "text": str(added.get("text") or "已加入现有手账。")},
                needs_confirm=False,
            )
        if len(source_ids) != 1:
            return _clarify("journal.preview", "一次只预览把一条已完成的奇遇加入手账，请指出具体是哪一条记录。", ask="ask:journal_source")
        from app.agents.loop.confirm import _source_state

        source_id = source_ids[0]
        try:
            uuid.UUID(source_id)
        except ValueError:
            return _error("NOT_FOUND", "没找到这条属于当前行程的记录，手账没有变化。")
        state = _source_state(runtime, ctx.owner_id, str(ctx.trip_id), source_id)
        if not state.get("exists"):
            return _error("NOT_FOUND", "没找到这条属于当前行程的记录，手账没有变化。")
        if state.get("allowed"):
            return _ok("journal.unchanged", "这条记录已经加入手账，不需要重复授权。", model_result={"status": "unchanged", "text": "这条记录已经加入手账。"})
        if not state.get("note"):
            return _clarify("journal.preview", "这条记录还没有可写入的原话，先补充一句再预览加入手账。", ask="ask:journal_note")
        card = {
            "card_id": str(uuid.uuid4()),
            "summary": "加入指定来源并生成手账",
            "sources": [{"alias": "source_1", "source": source_id, "version": state["version"]}],
            "status": "pending",
        }
        pending = read_pending(runtime, ctx.owner_id, ctx.pending_key) or {}
        after = dict(pending)
        after["journal_card"] = card
        after.pop("ask", None)
        after.pop("spoken", None)
        if not merge_pending(runtime, ctx.owner_id, ctx.pending_key, pending, after):
            return _error("PENDING_CHANGED", "待确认卡片已变化，请重新预览一次。")
        text = "已生成待确认提案：把这条记录加入手账并重新生成。确认前不会授权素材或改写手账。"
        return _ok(
            "journal.preview",
            text,
            payload={"journal_card": card, "needs_confirm": True},
            model_result={"status": "proposed", "action": "journal.preview", "journal_card": card, "needs_confirm": True, "text": text},
            needs_confirm=True,
        )
    if action == "generate":
        moments = recall_moments(runtime, ctx.owner_id, trip_uuid, view="timeline")
        items = [item for item in (moments.get("items") or []) if isinstance(item, dict)]
        latest = latest_book_id(runtime, ctx.owner_id, trip_uuid)
        preview = {"journal_id": str(latest) if latest is not None else "", "moments": items[:8], "revision": moments.get("revision")}
        if items:
            pending = read_pending(runtime, ctx.owner_id, ctx.pending_key) or {}
            after = dict(pending)
            after["journal_preview"] = preview
            after.pop("ask", None)
            after.pop("spoken", None)
            if not merge_pending(runtime, ctx.owner_id, ctx.pending_key, pending, after):
                return _error("PENDING_CHANGED", "待确认卡片已变化，请重新预览一次。")
        text = "已生成手账素材预览，确认前还没有生成正式手账。回复“写入手账”或点击“写入手账”后才会生成。" if items else "目前还没有可用于生成手账的记录。"
        return _ok(
            "journal.preview",
            text,
            payload={"journal": preview},
            model_result={"status": "ok" if items else "empty", "action": "journal.preview", "journal": preview, "text": text},
        )
    latest = latest_book_id(runtime, ctx.owner_id, trip_uuid)
    text_in = str(args.get("text") or spoken or "").strip()
    if latest is not None and text_in:
        try:
            preview = await preview_patch(runtime, ctx.owner_id, latest, text_in)
        except TripError as exc:
            if exc.code in {"PAGE_MISSING", "PAGE_CONFLICT"}:
                return _clarify("journal.preview", "没定位到要改的那一页，请说明第几页或哪一段。", ask="ask:journal_page")
            return _error(exc.code or "ERROR", "这次手账预览没有生成，手账保持原样。")
        if preview.get("adoptable") is False:
            return _ok(
                "journal.unchanged",
                "这一页已经是现在的写法，没有可采用的差异。",
                payload={"journal": preview},
                model_result={"status": "unchanged", "action": "journal.unchanged", "journal": preview},
            )
        pending = read_pending(runtime, ctx.owner_id, ctx.pending_key) or {}
        after = dict(pending)
        after["journal"] = preview
        after.pop("ask", None)
        after.pop("spoken", None)
        if not merge_pending(runtime, ctx.owner_id, ctx.pending_key, pending, after):
            return _error("PENDING_CHANGED", "待确认卡片已变化，请重新预览一次。")
        text = "这是手账展示层预览，确认前正文不会改。"
        return _ok(
            "journal.patch",
            text,
            payload={"journal": preview, "needs_confirm": True},
            model_result={"status": "proposed", "action": "journal.patch", "journal": preview, "needs_confirm": True, "text": text},
            needs_confirm=True,
        )
    recall = recall_moments(runtime, ctx.owner_id, trip_uuid, view="timeline")
    items = [item for item in (recall.get("items") or []) if isinstance(item, dict)]
    preview = {"journal_id": str(latest) if latest is not None else "", "moments": items[:8], "revision": recall.get("revision")}
    if items and latest is None:
        pending = read_pending(runtime, ctx.owner_id, ctx.pending_key) or {}
        after = dict(pending)
        after["journal_preview"] = preview
        after.pop("ask", None)
        after.pop("spoken", None)
        merge_pending(runtime, ctx.owner_id, ctx.pending_key, pending, after)
    text = "这是手账素材预览，当前没有修改任何正文。" if (latest is not None or items) else "这趟还没有手账或可预览的记录。"
    return _ok(
        "journal.preview",
        text,
        payload={"journal": preview},
        model_result={"status": "ok" if (latest is not None or items) else "empty", "action": "journal.preview", "journal": preview, "text": text},
    )


def _h_manage_trip_draft(runtime, ctx, args, key, spoken):
    """作用：对话新建行程草案的工具适配器，复用与旧 Overlay 相同的草案业务服务。
    输入：runtime、ctx、已校验的结构化字段、幂等前缀和用户原话。
    输出：trip.ask、trip.draft 或确认/取消结果；只写待确认草案。
    """
    from app.agents.companion.service import now_of
    from app.services.trip_drafts import _FINALIZE_WORDS, advance_draft, looks_like_create, read_pending_draft
    from app.services.trips import TripError

    thread_id = ctx.thread_id
    if not thread_id:
        return _clarify("trip.ask", "先在当前对话里开始创建行程，告诉我目的地、日期、人数和预算。", ask="ask:trip_create")
    action = str(args.get("action") or "update")
    model_fields: dict = {}
    model_reply = str(args.get("reply") or "").strip() or None
    if action == "confirm":
        raw_spoken = (spoken or "").strip()
        spoken_text = raw_spoken if raw_spoken and _FINALIZE_WORDS.fullmatch(raw_spoken) else "确认"
        model_reply = None
    elif action == "cancel":
        spoken_text = "取消"
        model_reply = None
    else:
        spoken_text = spoken or ""
        today = now_of(runtime).date()
        city = str(args.get("city") or "").strip()
        if city:
            model_fields["city"] = city
        dates: list[str] = []
        for raw in args.get("dates") or []:
            item = str(raw or "").strip()
            if not item:
                continue
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", item):
                parsed = [item]
            else:
                parsed = _find_dates(item, today)
            for value in parsed:
                if value and value not in dates:
                    dates.append(value)
        if dates:
            model_fields["dates"] = dates[:15]
        day_count = args.get("days")
        if day_count is None and dates:
            day_count = len(dates)
        if day_count is not None:
            model_fields["days"] = int(day_count)
        if args.get("party_size") is not None:
            model_fields["party_size"] = int(args["party_size"])
        if args.get("budget_yuan") is not None:
            model_fields["budget_fen"] = int(args["budget_yuan"]) * 100
        activities = []
        for name in args.get("activities") or []:
            label = str(name or "").strip()
            if not label:
                continue
            activities.append(_activity(f"draft-{uuid.uuid4().hex[:8]}", label, label, 1, "10:00"))
        if activities:
            model_fields["activities"] = activities
        if model_fields and read_pending_draft(runtime, ctx.owner_id, thread_id) is None and not looks_like_create(spoken_text):
            # 模型已判定为新建行程，用规范化原话触发同一业务服务，避免旧关键词门槛拒绝结构化调用。
            city_label = str(model_fields.get("city") or "")
            span = model_fields.get("days") or len(model_fields.get("dates") or [])
            phrase = f"我想去{city_label}玩{span}天" if city_label and span else f"我想新建一趟行程 {city_label}".strip()
            spoken_text = phrase
    try:
        result = advance_draft(
            runtime,
            ctx.owner_id,
            thread_id,
            spoken_text,
            model_fields=model_fields or None,
            model_reply=model_reply,
        )
    except TripError as exc:
        return _error(exc.code or "ERROR", "这份行程草案暂时不能保存，当前没有创建正式行程。")
    if not result:
        if action in {"confirm", "cancel"}:
            return _clarify("trip.ask", "当前没有待确认的行程草案。想新建行程的话，告诉我目的地、日期、人数和预算。", ask="ask:trip_create")
        return _clarify("trip.ask", "想新建哪里的行程？告诉我目的地、日期、人数和预算。", ask="ask:trip_create")
    action_out = str(result.get("action") or "trip.ask")
    text_out = str(result.get("text") or "")
    payload = {
        field: result[field]
        for field in ("trip_draft", "trip_id", "plan", "suggestions", "needs_confirm", "ask", "missing_slot")
        if result.get(field) is not None
    }
    model_result = {"status": "ok" if action_out != "trip.ask" else "needs_clarification", "action": action_out, "text": text_out}
    if result.get("missing_slot"):
        model_result["missing_slot"] = result["missing_slot"]
    if result.get("trip_draft"):
        draft = result["trip_draft"]
        model_result["trip_draft"] = {
            "draft_id": draft.get("draft_id"),
            "city": draft.get("city"),
            "dates": draft.get("dates") or [],
            "days": draft.get("days"),
            "party_size": draft.get("party_size"),
            "budget_fen": draft.get("budget_fen"),
        }
    return _ok(
        action_out,
        text_out,
        payload=payload,
        model_result=model_result,
        status="needs_clarification" if action_out == "trip.ask" else "ok",
    )


def _h_plan_trip_itinerary(runtime, ctx, args, key, spoken):
    """作用：基于地图/天气/距离/偏好生成结构化行程推荐，只更新待确认推荐，不写入正式行程。
    输入：runtime、ctx、已校验的规划参数（城市/日期/天数/范围/兴趣）、幂等前缀和用户原话。
    输出：带 suggestions 的结构化决策；草案阶段同时维护待确认草案。
    """
    from app.services.itinerary_planner import extract_interests, plan_itinerary, plan_itinerary_from_location
    from app.services.trip_chat import _save_suggestions
    from app.services.trip_drafts import advance_draft, read_pending_draft

    city = str(args.get("city") or "").strip()
    origin = str(args.get("origin") or "").strip()
    radius_m = args.get("radius_m")
    day_hint = args.get("day")
    interests = [str(item).strip() for item in (args.get("interests") or []) if str(item).strip()]
    dates = [str(item).strip() for item in (args.get("dates") or []) if str(item).strip()]
    days = args.get("days")
    from app.services.trip_drafts import parse_fields as _parse_trip_fields

    rule_fields = _parse_trip_fields(runtime, spoken) if spoken else {}
    if rule_fields.get("dates"):
        dates = list(rule_fields["dates"])
    if rule_fields.get("days") and days is None:
        days = int(rule_fields["days"])

    if ctx.trip_id:
        plan_city = city or ctx.city
        if not plan_city:
            return _clarify("chat", "想给哪座城市规划路线？直接告诉我城市名就好。", ask="ask:plan_city")
        plan_dates = dates or ctx.dates
        plan_days = days or ctx.days
        pending = read_pending(runtime, ctx.owner_id, ctx.trip_id) or {}
        existing = [str(item.get("name") or "") for item in ctx.activities if str(item.get("name") or "").strip()]
        existing += [str(item.get("name") or "") for item in (pending.get("suggested") or []) if isinstance(item, dict) and item.get("name")]
        trip_uuid = uuid.UUID(str(ctx.trip_id))
        if origin:
            planned = plan_itinerary_from_location(
                runtime,
                ctx.owner_id,
                city=plan_city,
                origin=origin,
                dates=plan_dates,
                days=plan_days,
                day=day_hint,
                existing_names=existing,
                interests=interests,
                radius_m=int(radius_m or 3000),
                key=f"{key}-plan",
                trip_id=trip_uuid,
            )
        else:
            planned = plan_itinerary(
                runtime,
                ctx.owner_id,
                city=plan_city,
                dates=plan_dates,
                days=plan_days,
                existing_names=existing,
                interests=interests or extract_interests(spoken, plan_city),
                key=f"{key}-plan",
                trip_id=trip_uuid,
            )
        fresh = planned.get("suggestions") or []
        if not fresh:
            text = str(planned.get("text") or "暂时没有找到新的推荐地点，可以换个范围或偏好再试试。")
            return _ok("chat", text, payload={"suggestions": []})
        from app.services.trip_chat import align_suggestions_for_existing

        plan_ctx = {
            "dates": plan_dates or [],
            "days": plan_days or 1,
        }
        fresh = align_suggestions_for_existing(fresh, list(ctx.activities or []), plan_ctx) or fresh
        _save_suggestions(runtime, ctx.owner_id, ctx.trip_id, fresh, replace_target=None)
        names_text = "、".join(str(item.get("name") or "") for item in fresh)
        text = f"给你挑了几处可以加到现有行程里的景点：{names_text}。勾选想去的景点后点“加入所选”，我会把选中的景点和原行程一起重新排好时间。"
        return _ok(
            "itinerary.recommend",
            text,
            payload={"suggestions": fresh, "replace_target": None, "plan_days": []},
            model_result={"status": "ok", "text": text, "city": plan_city, "suggestions": len(fresh)},
        )

    if not ctx.thread_id:
        return _clarify("chat", "想先给哪座城市做路线推荐？告诉我城市和日期就行。", ask="ask:plan_city")
    thread_id = ctx.thread_id
    pending_draft = read_pending_draft(runtime, ctx.owner_id, thread_id) or (ctx.draft if isinstance(ctx.draft, dict) else None)
    if not pending_draft:
        plan_city = city or ctx.city
        if not plan_city:
            return _clarify("chat", "想先给哪座城市做路线推荐？告诉我城市和日期就行。", ask="ask:plan_city")
        span = int(days or len(dates) or 2)
        fields: dict = {"city": plan_city}
        if dates:
            fields["dates"] = dates
        if days is not None:
            fields["days"] = int(days)
        advance_draft(runtime, ctx.owner_id, thread_id, spoken or f"我想去{plan_city}玩{span}天", model_fields=fields)
        pending_draft = read_pending_draft(runtime, ctx.owner_id, thread_id) or {}
    plan_city = city or str(pending_draft.get("city") or ctx.city or "").strip()
    if not plan_city:
        return _clarify("chat", "想先给哪座城市做路线推荐？告诉我城市和日期就行。", ask="ask:plan_city")
    plan_dates = dates or [str(item) for item in (pending_draft.get("dates") or []) if str(item)]
    plan_days = days or pending_draft.get("days") or len(plan_dates) or 1
    existing = [str(item.get("name") or "") for item in (pending_draft.get("activities") or []) if isinstance(item, dict) and item.get("name")]
    existing += [str(item.get("name") or "") for item in (pending_draft.get("suggested") or []) if isinstance(item, dict) and item.get("name")]
    if origin:
        planned = plan_itinerary_from_location(
            runtime,
            ctx.owner_id,
            city=plan_city,
            origin=origin,
            dates=plan_dates,
            days=plan_days,
            day=day_hint,
            existing_names=existing,
            interests=interests,
            radius_m=int(radius_m or 3000),
            key=f"draft-{thread_id}-plan",
            trip_id=None,
        )
    else:
        planned = plan_itinerary(
            runtime,
            ctx.owner_id,
            city=plan_city,
            dates=plan_dates,
            days=plan_days,
            existing_names=existing,
            interests=interests or extract_interests(spoken, plan_city),
            key=f"draft-{thread_id}-plan",
            trip_id=None,
        )
    fresh = planned.get("suggestions") or []
    if not fresh:
        text = str(planned.get("text") or "暂时没有找到新的推荐地点，可以换个范围或偏好再试试。")
        return _ok("chat", text, payload={"suggestions": []})
    request_text = f"在{origin}附近推荐路线" if origin else "推荐路线"
    result = advance_draft(
        runtime,
        ctx.owner_id,
        thread_id,
        request_text,
        model_reply=str(planned.get("text") or ""),
        model_suggestions=fresh,
    )
    if not result:
        result = {"action": "chat", "text": str(planned.get("text") or "给你整理了几处推荐地点。"), "suggestions": fresh}
    payload = {
        field: result[field]
        for field in ("trip_draft", "trip_id", "plan", "suggestions", "needs_confirm", "ask", "missing_slot")
        if result.get(field) is not None
    }
    action_out = str(result.get("action") or "chat")
    text_out = str(result.get("text") or planned.get("text") or "给你整理了几处推荐地点。")
    model_result = {
        "status": "needs_clarification" if action_out == "trip.ask" else "ok",
        "action": action_out,
        "text": text_out,
        "city": plan_city,
        "suggestions": len(fresh),
    }
    return _ok(action_out, text_out, payload=payload, model_result=model_result, status=model_result["status"])


async def _h_journal_action(runtime, ctx, args, key, spoken):
    """作用：手账与旅行记录工具适配器，复用既有手账/奇遇业务执行层。
    输入：runtime、ctx、结构化动作和文本、幂等前缀与用户原话。
    输出：结构化状态；涉及写入时仍走既有预览/确认或记录业务约束。
    """
    if not ctx.trip_id:
        return _clarify("journal.ask", "手账属于正式行程，先创建或进入一趟旅行再处理手账和记录。", ask="ask:journal_trip")
    action = str(args.get("action") or "preview")
    text_in = str(args.get("text") or spoken or "").strip()
    source_ids = [str(item).strip() for item in (args.get("source_ids") or []) if str(item).strip()]
    from app.journal.attach import add_moments_from_chat, is_add_to_journal_request
    from app.journal.pages import delete_journal_page

    if action == "delete_page":
        try:
            removed = delete_journal_page(runtime, ctx.owner_id, uuid.UUID(str(ctx.trip_id)), spoken=text_in or spoken)
        except Exception as exc:
            code = getattr(exc, "code", "ERROR")
            text = {
                "NO_JOURNAL": "这趟还没有手账，没有可删除的页面。",
                "LAST_PAGE": "手账只剩最后一页了，不能删除；可以先修改这一页。",
                "PAGE_MISSING": "没有找到要删除的那一页，请说明是第几页。",
            }.get(code, "这次删除没有成功，手账保持原样。")
            return _error(code, text)
        title = removed.get("removed_title") or ""
        text_out = f"已删除手账的一页{f'「{title}」' if title else ''}，现在还有 {removed.get('page_count')} 页。"
        return _ok(
            "journal.delete_page",
            text_out,
            payload={"journal": removed["journal"]},
            model_result={"status": "ok", "action": "journal.delete_page", "journal": removed["journal"], "text": text_out},
            needs_confirm=False,
        )

    moment_only = bool(source_ids) and all(re.fullmatch(r"m\d+", sid, re.I) for sid in source_ids)
    direct_add = False
    if not source_ids:
        direct_add = action == "join" or (action in {"include", "append", "record", "generate"} and is_add_to_journal_request(text_in))
    elif moment_only:
        direct_add = action in {"join", "include", "append"} or is_add_to_journal_request(text_in)
    if direct_add:
        added = await add_moments_from_chat(
            runtime,
            ctx.owner_id,
            uuid.UUID(str(ctx.trip_id)),
            text_in,
            key,
            thread_id=ctx.thread_id,
            source_ids=source_ids or None,
        )
        if added.get("journal") is None:
            return _error("NOT_FOUND", str(added.get("text") or "还没有可以加入手账的记录。"))
        return _ok(
            "journal.generate",
            str(added.get("text") or "已加入现有手账。"),
            payload={"journal": added["journal"]},
            model_result={"status": "ok", "action": "journal.generate", "journal": added["journal"], "text": str(added.get("text") or "已加入现有手账。")},
            needs_confirm=False,
        )
    if action in {"preview", "include", "generate"}:
        mapped = "generate" if action == "generate" else action
        return await _h_preview_journal_change(
            runtime,
            ctx,
            {"action": mapped, "source_ids": source_ids, "text": text_in},
            key,
            spoken,
        )
    journal_text = text_in or spoken or ""
    if action == "complete" and not re.search(r"(完成|做完|找到了|标一下)", journal_text):
        journal_text = f"{journal_text} 这次奇遇完成了".strip()
    elif action == "join" and not re.search(r"(手账|放进去|写进去|收进去)", journal_text):
        journal_text = f"{journal_text} 写进手账".strip()
    from app.agents.companion.service import _journal_overlay

    result = await _journal_overlay(
        runtime,
        ctx.owner_id,
        uuid.UUID(str(ctx.trip_id)),
        journal_text,
        key,
        ctx.thread_id,
        model_text="",
        journal_only=True,
    )
    if not result:
        return _clarify("journal.ask", "想对手账或旅行记录做什么？可以告诉我要记录什么、查哪段原话、移出或更正哪条记录。", ask="ask:journal")
    action_out = str(result.get("action") or "journal.preview")
    text_out = str(result.get("text") or "")
    payload = {field: value for field, value in result.items() if field not in {"action", "text", "tool_trace"}}
    model_result = {
        "status": "ok",
        "action": action_out,
        "text": text_out,
    }
    for field in ("journal", "quest", "refs", "missing_slot", "ask"):
        if result.get(field) is not None:
            model_result[field] = result[field]
    return _ok(
        action_out,
        text_out,
        payload=payload,
        model_result=model_result,
        needs_confirm=bool(result.get("needs_confirm")),
        status="needs_clarification" if result.get("ask") else "ok",
    )


def _h_trip_expense(runtime, ctx, args, key, spoken):
    """作用：对话记账与账单查询适配器，复用 expenses 业务服务。"""
    from app.services.expenses import CATEGORIES, _guess_category, add_expense_from_chat, delete_expense, expense_summary, parse_expense_request, summary_text

    if not ctx.trip_id:
        return _clarify("expense.ask", "记账属于一趟旅行，先在对话里创建或进入一趟旅行，再告诉我花了多少。", ask="ask:expense_trip")
    action = str(args.get("action") or "summary")
    raw_text = str(args.get("text") or spoken or "").strip()
    if action == "summary":
        summary = expense_summary(runtime, ctx.owner_id, uuid.UUID(str(ctx.trip_id)))
        text_out = summary_text(summary)
        return _ok("expense.summary", text_out, payload={"summary": summary}, model_result={"status": "ok", "action": "expense.summary", "summary": summary, "text": text_out})
    if action == "list":
        summary = expense_summary(runtime, ctx.owner_id, uuid.UUID(str(ctx.trip_id)))
        text_out = summary_text(summary)
        return _ok("expense.list", text_out, payload={"summary": summary, "items": summary.get("items") or []}, model_result={"status": "ok", "action": "expense.list", "summary": summary, "items": summary.get("items") or [], "text": text_out})
    if action == "delete":
        expense_id = str(args.get("expense_id") or "").strip()
        if not expense_id:
            parsed = parse_expense_request(raw_text)
            if parsed and parsed.get("action") == "summary":
                summary = expense_summary(runtime, ctx.owner_id, uuid.UUID(str(ctx.trip_id)))
                text_out = summary_text(summary)
                return _ok("expense.summary", text_out, payload={"summary": summary}, model_result={"status": "ok", "action": "expense.summary", "summary": summary, "text": text_out})
            return _clarify("expense.ask", "想删除哪一笔消费？告诉我项目和金额，或者先去账单里看编号。", ask="ask:expense_delete")
        try:
            delete_expense(runtime, ctx.owner_id, uuid.UUID(str(ctx.trip_id)), expense_id)
        except Exception as exc:
            code = getattr(exc, "code", "ERROR")
            return _error(code, "没有找到这笔消费，或它已经删掉了。")
        summary = expense_summary(runtime, ctx.owner_id, uuid.UUID(str(ctx.trip_id)))
        text_out = "已删除这笔消费。" + summary_text(summary)
        return _ok("expense.delete", text_out, payload={"summary": summary}, model_result={"status": "ok", "action": "expense.delete", "summary": summary, "text": text_out})
    # action == add
    parsed = parse_expense_request(raw_text) or {}
    amount_fen = None
    if args.get("amount_fen") is not None:
        amount_fen = int(args["amount_fen"])
    elif args.get("amount_yuan") is not None:
        amount_fen = int(round(float(args["amount_yuan"]) * 100))
    elif parsed.get("action") == "add":
        amount_fen = int(parsed.get("amount_fen") or 0)
    if not amount_fen:
        return _clarify("expense.ask", "想记多少钱？告诉我金额和消费项目，例如“记一笔 海南鸡饭 20 元”。", ask="ask:expense_amount")
    title = str(args.get("title") or "").strip() or str(parsed.get("title") or "").strip() or "一笔支出"
    category = str(args.get("category") or "").strip() or str(parsed.get("category") or "").strip()
    if category not in CATEGORIES:
        category = _guess_category(f"{title} {raw_text}")
    try:
        added = add_expense_from_chat(
            runtime,
            ctx.owner_id,
            uuid.UUID(str(ctx.trip_id)),
            f"{key}-expense",
            raw_text,
            {"action": "add", "amount_fen": amount_fen, "title": title, "category": category},
        )
    except Exception as exc:
        code = getattr(exc, "code", "ERROR")
        return _error(code, "这笔账没有记上，请再试一次。")
    saved = added.get("expense") or {}
    summary = added.get("summary") or {}
    title_out = str(saved.get("title") or title)
    amount_out = int(saved.get("amount_fen") or amount_fen)
    yuan_out = f"{amount_out / 100:.2f}".rstrip("0").rstrip(".")
    text_out = f"已记下：{title_out} {yuan_out} 元（{category}）。" + summary_text(summary)
    return _ok(
        "expense.add",
        text_out,
        payload={"expense": saved, "summary": summary},
        model_result={"status": "ok", "action": "expense.add", "expense": saved, "summary": summary, "text": text_out},
        needs_confirm=False,
    )


def _lookup_tool(runtime, ctx, operation: str, params: dict, key: str) -> dict:
    from app.tools.gateway import lookup

    try:
        return lookup(runtime, ctx.owner_id, {"operation": operation, "params": params}, f"{key}-agent-{operation}-{uuid.uuid4().hex[:6]}")
    except Exception as exc:
        return {"status": "error", "error": getattr(exc, "code", "ERROR"), "items": [], "warnings": []}


def _h_get_weather(runtime, ctx, args, key, spoken):
    from app.agents.companion.service import now_of

    city = str(args.get("city") or ctx.city or "").strip()
    if not city:
        return _clarify("weather.ask", "想查哪座城市的天气？直接告诉我城市名就好。", ask="ask:weather")
    today = now_of(runtime).date()
    raw_date = str(args.get("date") or "").strip()
    date = raw_date
    if date:
        found = _find_dates(date, today)
        if found:
            date = found[0]
        elif not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            return _error("INVALID_INPUT", "天气日期格式不正确，请使用 YYYY-MM-DD。")
    else:
        dates = [item for item in (ctx.dates or []) if item]
        date = dates[0] if dates else today.isoformat()
    result = _lookup_tool(runtime, ctx, "weather", {"city": city, "date": date, "extensions": "all"}, key)
    items = result.get("items") or []
    status = str(result.get("status") or "")
    if status == "unavailable" and "WRONG_CITY" in (result.get("warnings") or []) and city.endswith("市"):
        alt = _lookup_tool(runtime, ctx, "weather", {"city": city[:-1], "date": date, "extensions": "all"}, key)
        if alt.get("status") == "ok":
            result, items, status = alt, alt.get("items") or [], "ok"
    text = ""
    if status == "ok" and items and isinstance(items[0], dict):
        text = f"{items[0].get('city') or city} {date} 天气：{items[0].get('text') or '天气未知'}。"
    return _ok(
        "weather.query",
        text,
        payload={"weather": result},
        model_result={
            "status": status or "error",
            "city": city,
            "date": date,
            "items": items,
            "warnings": result.get("warnings") or [],
            "text": text,
        },
    )


def _h_search_places(runtime, ctx, args, key, spoken):
    city = str(args.get("city") or ctx.city or "").strip()
    keywords = str(args.get("keywords") or "景点").strip() or "景点"
    if not city:
        return _clarify("places.ask", "想查哪座城市的地点或景点？告诉我城市名和地点关键词。", ask="ask:places")
    result = _lookup_tool(runtime, ctx, "poi", {"keywords": keywords, "region": city, "city_limit": True}, key)
    items = result.get("items") or []
    status = str(result.get("status") or "")
    return _ok(
        "places.query",
        "",
        payload={"places": result},
        model_result={
            "status": status or "error",
            "city": city,
            "keywords": keywords,
            "items": items,
            "warnings": result.get("warnings") or [],
        },
    )


_COORD_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


def _coordinate_text(value: str) -> str:
    match = _COORD_RE.match(str(value or "").strip())
    if not match:
        return ""
    try:
        lng, lat = float(match.group(1)), float(match.group(2))
    except ValueError:
        return ""
    if not (-180 <= lng <= 180 and -90 <= lat <= 90):
        return ""
    return f"{match.group(1)},{match.group(2)}"


def _activity_location(item: dict) -> str:
    coord = _coordinate_text(str(item.get("location") or ""))
    if coord:
        return coord
    lnglat = item.get("lnglat")
    if isinstance(lnglat, (list, tuple)) and len(lnglat) == 2:
        try:
            return _coordinate_text(f"{float(lnglat[0])},{float(lnglat[1])}")
        except (TypeError, ValueError):
            return ""
    return ""


def _find_place_activity(ctx, value: str) -> dict | None:
    target = _normalize_place(str(value or ""))
    if not target:
        return None
    activities = [item for item in (ctx.activities or []) if isinstance(item, dict)]
    for exact in (True, False):
        matches = []
        for item in activities:
            keys = [item.get("id"), item.get("name"), item.get("place"), *(item.get("aliases") or [])]
            for raw in keys:
                normalized = _normalize_place(str(raw or ""))
                if not normalized:
                    continue
                if exact and target == normalized:
                    matches.append(item)
                    break
                if not exact and len(target) >= 2 and len(normalized) >= 2 and (target in normalized or normalized in target):
                    matches.append(item)
                    break
        unique = {str(item.get("id") or id(item)): item for item in matches}
        if len(unique) > 1:
            return None  # 同名多地点必须澄清，不能自动挑第一个
        if len(unique) == 1:
            return next(iter(unique.values()))
    return None


def _ambiguous_place_activities(ctx, value: str) -> list[dict]:
    target = _normalize_place(str(value or ""))
    if not target:
        return []
    matches: dict[str, dict] = {}
    for item in (ctx.activities or []):
        if not isinstance(item, dict):
            continue
        keys = [item.get("id"), item.get("name"), item.get("place"), *(item.get("aliases") or [])]
        if any(_normalize_place(str(raw or "")) == target for raw in keys if raw not in (None, "")):
            matches[str(item.get("id") or id(item))] = item
    return list(matches.values()) if len(matches) > 1 else []


def _resolve_place(runtime, ctx, *, name: str, ref: str, city: str, key: str) -> dict | None:
    """作用：把一个地点名或引用解析成可查询的地点信息。
    输入：name 为地点名；ref 为可选引用/坐标；city 为城市；key 为幂等前缀。
    输出：含 name、ref、location 的字典；完全无法解析时返回 None。
    """
    name = str(name or "").strip()
    ref = str(ref or "").strip()
    if not name and not ref:
        return None
    if ref:
        coord = _coordinate_text(ref)
        if coord:
            return {"name": name or coord, "ref": "", "location": coord}
    activity = _find_place_activity(ctx, name) if name else None
    if activity is None and ref:
        activity = _find_place_activity(ctx, ref)
    if activity is not None:
        location = _activity_location(activity)
        label = str(activity.get("name") or name or ref)
        if location:
            return {"name": label, "ref": str(activity.get("id") or ref or ""), "location": location}
        name = label
        ref = str(activity.get("id") or ref or "")
    term = name or ref
    if term and (city or getattr(runtime, "profile", "fixture") != "live"):
        found = _lookup_tool(runtime, ctx, "poi", {"keywords": term, "region": city, "city_limit": True}, key)
        if found.get("status") in {"ok", "partial"}:
            for row in found.get("items") or []:
                if not isinstance(row, dict):
                    continue
                location = _coordinate_text(str(row.get("location") or ""))
                if location or getattr(runtime, "profile", "fixture") != "live":
                    return {
                        "name": str(row.get("name") or term),
                        "ref": str(row.get("id") or ref or ""),
                        "location": location,
                    }
    if getattr(runtime, "profile", "fixture") != "live":
        return {"name": name or ref, "ref": ref or name, "location": ""}
    if ref:
        return {"name": name or ref, "ref": ref, "location": ""}
    return None


def _route_mode_settings(args: dict) -> tuple[str, str, str]:
    mode = str(args.get("mode") or "walk").strip().lower()
    mapping = {
        "walk": ("walking", "walk", "步行"),
        "walking": ("walking", "walk", "步行"),
        "drive": ("driving", "drive", "驾车"),
        "driving": ("driving", "drive", "驾车"),
        "transit": ("transit", "transit", "公共交通"),
        "bus": ("transit", "transit", "公共交通"),
        "metro": ("transit", "transit", "公共交通"),
        "bike": ("bicycling", "bike", "骑行"),
        "bicycling": ("bicycling", "bike", "骑行"),
    }
    return mapping.get(mode, ("", mode, mode))


def _h_get_route(runtime, ctx, args, key, spoken):
    origin_ref = str(args.get("origin_ref") or "").strip()
    dest_ref = str(args.get("destination_ref") or "").strip()
    if not origin_ref or not dest_ref:
        return _clarify("route.ask", "想查哪两个地点之间的路线？请先选定起点和终点。", ask="ask:route")
    city = str(ctx.city or "").strip()
    operation, mode, label = _route_mode_settings(args)
    if not operation:
        return _error("MODE_UNSUPPORTED", f"暂不支持「{label}」路线查询，请选择步行、驾车、公共交通或骑行。")
    origin = _resolve_place(runtime, ctx, name="", ref=origin_ref, city=city, key=key)
    destination = _resolve_place(runtime, ctx, name="", ref=dest_ref, city=city, key=key)
    params = {
        "origin_ref": (origin or {}).get("ref") or origin_ref,
        "destination_ref": (destination or {}).get("ref") or dest_ref,
        "mode": operation,
    }
    if mode == "transit" and city:
        params["city"] = city
        params["cityd"] = city
    if (origin or {}).get("location"):
        params["origin"] = origin["location"]
    if (destination or {}).get("location"):
        params["destination"] = destination["location"]
    if getattr(runtime, "profile", "fixture") == "live" and (
        not (origin or {}).get("location") or not (destination or {}).get("location")
    ):
        return _clarify("route.ask", "没有定位到起点或终点，请先说出具体地点名和所在城市。", ask="ask:route")
    result = _lookup_tool(runtime, ctx, operation, params, key)
    items = result.get("items") or []
    status = str(result.get("status") or "")
    text = ""
    if status in {"ok", "partial"} and items and isinstance(items[0], dict):
        item = items[0]
        duration = item.get("duration_s")
        distance = item.get("distance_m")
        if isinstance(duration, int) and duration > 0:
            minutes = max(1, round(duration / 60))
            text = f"{label}约 {minutes} 分钟" + (f"，距离约 {distance} 米。" if isinstance(distance, int) else "。")
        else:
            text = f"{label}距离已查到，但时长暂时没有拿到，不能凭空估算。"
    return _ok(
        "route.query",
        text,
        payload={"route": result},
        model_result={
            "status": status or "error",
            "mode": mode,
            "origin_ref": params["origin_ref"],
            "destination_ref": params["destination_ref"],
            "items": items,
            "warnings": result.get("warnings") or [],
            "text": text,
        },
    )


def _h_get_distance(runtime, ctx, args, key, spoken):
    city = str(args.get("city") or ctx.city or "").strip()
    origin_name_arg = str(args.get("origin") or "").strip()
    origin_ref_arg = str(args.get("origin_ref") or "").strip()
    dest_name_arg = str(args.get("destination") or "").strip()
    dest_ref_arg = str(args.get("destination_ref") or "").strip()
    if not (origin_name_arg or origin_ref_arg) or not (dest_name_arg or dest_ref_arg):
        return _clarify("distance.ask", "想查哪两个地点之间的距离？请告诉我起点和终点。", ask="ask:distance")
    for label_text, name_arg, ref_arg in (("起点", origin_name_arg, origin_ref_arg), ("终点", dest_name_arg, dest_ref_arg)):
        if name_arg and not ref_arg:
            ambiguous = _ambiguous_place_activities(ctx, name_arg)
            if ambiguous:
                names = "、".join(f"{item.get('name') or item.get('id')}（{item.get('id')}）" for item in ambiguous[:5])
                return _clarify(
                    "distance.ask",
                    f"{label_text}「{name_arg}」对应行程里的多个同名地点：{names}。请说明具体是哪一个，例如给出活动编号或补充地点标识。",
                    ask="ask:distance",
                    payload={"ambiguous": [{"id": str(item.get("id") or ""), "name": str(item.get("name") or "")} for item in ambiguous]},
                )
    operation, mode, label = _route_mode_settings(args)
    if not operation:
        return _error("MODE_UNSUPPORTED", f"暂不支持「{label}」距离查询，请选择步行、驾车、公共交通或骑行。")
    origin = _resolve_place(runtime, ctx, name=origin_name_arg, ref=origin_ref_arg, city=city, key=key)
    destination = _resolve_place(runtime, ctx, name=dest_name_arg, ref=dest_ref_arg, city=city, key=key)
    if origin is None or destination is None:
        if getattr(runtime, "profile", "fixture") == "live" and not city:
            return _clarify("distance.ask", "想查哪两个地点之间的距离？请告诉我在哪座城市，或说出更具体的地点名。", ask="ask:distance")
        missing = (origin_name_arg or origin_ref_arg) if origin is None else (dest_name_arg or dest_ref_arg)
        return _clarify("distance.ask", f"没找到地点「{missing}」，请换一个更具体的地点名。", ask="ask:distance")
    origin_name = origin.get("name") or origin_name_arg or origin_ref_arg
    dest_name = destination.get("name") or dest_name_arg or dest_ref_arg
    same_ref = bool(origin.get("ref")) and origin.get("ref") == destination.get("ref")
    same_location = bool(origin.get("location")) and origin.get("location") == destination.get("location")
    same_name = _normalize_place(origin_name) == _normalize_place(dest_name)
    if same_ref or same_location or same_name:
        payload = {
            "status": "ok",
            "items": [{"distance_m": 0, "duration_s": 0, "mode": operation}],
            "warnings": [],
        }
        text = f"{origin_name}和{dest_name}是同一地点，距离为 0 米。"
        return _ok(
            "distance.query",
            text,
            payload={"distance": payload},
            model_result={
                "status": "ok",
                "mode": mode,
                "origin": origin_name,
                "destination": dest_name,
                "distance_m": 0,
                "duration_s": 0,
                "items": payload["items"],
                "warnings": [],
                "text": text,
            },
        )
    if getattr(runtime, "profile", "fixture") == "live" and (not origin.get("location") or not destination.get("location")):
        if not city:
            return _clarify("distance.ask", "想查哪两个地点之间的距离？请告诉我在哪座城市，或说出更具体的地点名。", ask="ask:distance")
        missing = origin_name if not origin.get("location") else dest_name
        return _error("NOT_FOUND", f"没有定位到「{missing}」的位置，暂时算不出距离。")
    params = {
        "origin_ref": origin.get("ref") or origin_ref_arg or origin_name,
        "destination_ref": destination.get("ref") or dest_ref_arg or dest_name,
        "mode": operation,
    }
    if mode == "transit" and city:
        params["city"] = city
        params["cityd"] = city
    if origin.get("location"):
        params["origin"] = origin["location"]
    if destination.get("location"):
        params["destination"] = destination["location"]
    result = _lookup_tool(runtime, ctx, operation, params, key)
    status = str(result.get("status") or "")
    items = [row for row in (result.get("items") or []) if isinstance(row, dict)]
    item = items[0] if items else {}
    distance = item.get("distance_m") if isinstance(item.get("distance_m"), int) else None
    duration = item.get("duration_s") if isinstance(item.get("duration_s"), int) else None
    text = ""
    if status in {"ok", "partial"} and distance is not None:
        if distance >= 1000:
            distance_text = f"{distance / 1000:.2f}".rstrip("0").rstrip(".") + " 公里"
        else:
            distance_text = f"{distance} 米"
        prefix = f"从{origin_name}到{dest_name}"
        if isinstance(duration, int) and duration > 0:
            minutes = max(1, round(duration / 60))
            text = f"{prefix}距离约 {distance_text}，{label}约 {minutes} 分钟。"
        else:
            text = f"{prefix}距离约 {distance_text}，{label}时长暂时未知。"
    elif status == "not_connected":
        text = "高德地图还没有连接，暂时查不到两个地点之间的距离。"
    elif status == "timeout":
        text = "距离查询超时了，请稍后再试。"
    elif status == "empty":
        text = f"暂时查不到{origin_name}到{dest_name}的路线距离。"
    else:
        text = "暂时查不到这两个地点之间的距离。"
    return _ok(
        "distance.query",
        text,
        payload={"distance": result},
        model_result={
            "status": status or "error",
            "mode": mode,
            "origin": origin_name,
            "destination": dest_name,
            "distance_m": distance,
            "duration_s": duration,
            "items": items,
            "warnings": result.get("warnings") or [],
            "text": text,
        },
    )


def _h_select_itinerary_option(runtime, ctx, args, key, spoken):
    if not ctx.trip_id:
        return _clarify("ask", "当前还没有正式行程，暂时没有可采纳的行程备选方案。", ask="ask:itinerary")
    from app.services.trip_chat import adopt_itinerary_option
    from app.services.trips import TripError

    try:
        adopted = adopt_itinerary_option(
            runtime,
            ctx.owner_id,
            uuid.UUID(str(ctx.trip_id)),
            key,
            option_id=str(args.get("option_id") or ""),
            index=args.get("index"),
            kind=str(args.get("kind") or ""),
        )
    except TripError as exc:
        mapping = {
            "OPTION_EXPIRED": "没有待选的行程备选方案，或方案卡已过期，请重新检查行程。",
            "VERSION_CONFLICT": "行程已有新版本，这张备选方案卡不能直接采用，请重新检查后再选。",
            "OPTION_NOT_FOUND": "没找到这个备选方案，请按返回的编号或序号再选一次。",
            "BAD_OPTION": "这个备选方案信息不完整，不能直接采用。",
        }
        return _error(exc.code or "ERROR", mapping.get(exc.code, "这次采纳备选方案没有成功，行程保持原样。"))
    if adopted.get("proposal"):
        return _ok(
            "plan.propose",
            str(adopted.get("text") or ""),
            payload={
                "proposal": adopted["proposal"],
                "needs_confirm": True,
                "check": adopted.get("timing") or {},
                "changes": adopted.get("changes") or [],
            },
            model_result={
                "status": "proposed",
                "action": "plan.propose",
                "needs_confirm": True,
                "proposal": adopted["proposal"],
                "text": str(adopted.get("text") or ""),
            },
            needs_confirm=True,
        )
    return _error(
        "REJECTED",
        str(adopted.get("text") or "采纳这个备选方案后仍不能通过行程检查，行程保持原样。"),
        payload={"options": adopted.get("options") or [], "needs_confirm": False},
    )


def _h_search_memories(runtime, ctx, args, key, spoken):
    query = str(args.get("query") or spoken or "")
    items = []
    try:
        if getattr(runtime, "memory_enabled", False):
            from app.memory.service import recall

            rows = recall(runtime, ctx.owner_id, query)
            for row in rows or []:
                if isinstance(row, dict):
                    items.append({k: row.get(k) for k in ("id", "key", "value", "kind", "scope", "version", "source_ref") if row.get(k) is not None})
    except Exception:
        items = []
    return _ok("", "", model_result={"status": "ok", "query": query, "items": items})


def _h_get_user_preferences(runtime, ctx, args, key, spoken):
    items = [
        {"key": key_value, "value": item.get("value"), "scope": item.get("scope"), "version": item.get("version"), "source_ref": item.get("source_ref")}
        for key_value, item in (ctx.preferences or {}).items()
        if isinstance(item, dict) and not item.get("revoked")
    ]
    return _ok("", "", model_result={"status": "ok", "items": items})


def _h_get_trip_records(runtime, ctx, args, key, spoken):
    if not ctx.trip_id:
        return _ok("", "", model_result={"status": "ok", "items": []})
    try:
        from app.journal.book import list_trip_records

        listed = list_trip_records(runtime, ctx.owner_id, uuid.UUID(str(ctx.trip_id)))
        items = listed.get("items") or []
        kind = str(args.get("kind") or "")
        if kind:
            items = [item for item in items if str(item.get("kind") or "") == kind]
        result = [{k: item.get(k) for k in ("id", "kind", "title", "state", "text", "at", "in_journal") if item.get(k) is not None} for item in items[:30] if isinstance(item, dict)]
    except Exception:
        result = []
    return _ok("", "", model_result={"status": "ok", "items": result})


HANDLERS = {
    "get_trip_context": _h_get_trip_context,
    "get_itinerary": _h_get_itinerary,
    "search_trains": _h_search_trains,
    "search_hotels": _h_search_hotels,
    "get_weather": _h_get_weather,
    "search_places": _h_search_places,
    "search_nearby": _h_search_nearby,
    "get_route": _h_get_route,
    "get_distance": _h_get_distance,
    "get_task_candidates": _h_get_task_candidates,
    "select_candidate": _h_select_candidate,
    "refine_search": _h_refine_search,
    "get_more_results": _h_get_more_results,
    "check_itinerary_conflicts": _h_check_itinerary_conflicts,
    "arrange_itinerary": _h_arrange_itinerary,
    "preview_itinerary_change": _h_preview_itinerary_change,
    "select_itinerary_option": _h_select_itinerary_option,
    "preview_journal_change": _h_preview_journal_change,
    "journal_action": _h_journal_action,
    "manage_trip_draft": _h_manage_trip_draft,
    "plan_trip_itinerary": _h_plan_trip_itinerary,
    "search_memories": _h_search_memories,
    "get_user_preferences": _h_get_user_preferences,
    "trip_expense": _h_trip_expense,
    "get_trip_records": _h_get_trip_records,
}
