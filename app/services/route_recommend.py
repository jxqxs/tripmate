"""R9 路线可执行性预演：偏好检索 + M06 两段步行 + app/r9/recommend 纯计算。

只读服务。候选范围来自当前账号、当前旅行的业务表；不把虚构地点当成真实坐标，
不携带聊天或私人偏好访问地图。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from math import ceil

from sqlalchemy import text

from app.memory.preferences import list_preferences, retrieve_preferences
from app.services.trips import TripError, bind_user
from app.tools.gateway import lookup
from app.r9.recommend import Leg, Preference, Query, Scope, Stop, recommend as compute_recommend

ROUTE_TTL = timedelta(minutes=10)


def _now(runtime) -> datetime:
    clock = getattr(runtime, "clock", None)
    moment = clock() if clock is not None else datetime.now().astimezone()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return moment


def _parse_dt(value, fallback_tz) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=fallback_tz)
    return moment


def seed_route_fixture(
    runtime,
    owner_id: uuid.UUID,
    trip_id: uuid.UUID,
    *,
    context: dict,
    candidates: list[dict],
    legs: list[dict],
) -> dict:
    """项目工厂准备 QA 路线数据。全部写入按账号和旅行隔离的表。"""
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        trip = conn.execute(text("SELECT id FROM app.trips WHERE id = :id"), {"id": trip_id}).first()
        if trip is None:
            raise TripError(404, "NOT_FOUND")
        conn.execute(
            text(
                """
                INSERT INTO app.trip_route_context (
                  environment, trip_id, owner_id, origin_ref, origin_label, destination_ref, destination_label, provider
                ) VALUES (
                  :environment, :trip_id, :owner_id, :origin_ref, :origin_label, :destination_ref, :destination_label, :provider
                )
                ON CONFLICT (environment, trip_id) DO UPDATE SET
                  owner_id = EXCLUDED.owner_id, origin_ref = EXCLUDED.origin_ref, origin_label = EXCLUDED.origin_label,
                  destination_ref = EXCLUDED.destination_ref, destination_label = EXCLUDED.destination_label,
                  provider = EXCLUDED.provider
                """
            ),
            {
                "environment": runtime.environment,
                "trip_id": trip_id,
                "owner_id": owner_id,
                "origin_ref": str(context["origin_ref"]),
                "origin_label": str(context.get("origin_label") or ""),
                "destination_ref": str(context["destination_ref"]),
                "destination_label": str(context.get("destination_label") or ""),
                "provider": str(context.get("provider") or "fixture"),
            },
        )
        for candidate in candidates:
            conn.execute(
                text(
                    """
                    INSERT INTO app.route_candidates (
                      environment, trip_id, owner_id, ref, label, tags, stay_min, active
                    ) VALUES (
                      :environment, :trip_id, :owner_id, :ref, :label, :tags, :stay_min, true
                    )
                    ON CONFLICT (environment, trip_id, ref) DO UPDATE SET
                      owner_id = EXCLUDED.owner_id, label = EXCLUDED.label, tags = EXCLUDED.tags,
                      stay_min = EXCLUDED.stay_min, active = EXCLUDED.active
                    """
                ),
                {
                    "environment": runtime.environment,
                    "trip_id": trip_id,
                    "owner_id": owner_id,
                    "ref": str(candidate["ref"]),
                    "label": str(candidate["label"]),
                    "tags": list(candidate.get("tags") or []),
                    "stay_min": int(candidate["stay_min"]),
                    "active": bool(candidate.get("active", True)),
                },
            )
            conn.execute(
                text(
                    """
                    UPDATE app.route_candidates SET active = :active
                    WHERE environment = :environment AND trip_id = :trip_id AND ref = :ref
                    """
                ),
                {
                    "environment": runtime.environment,
                    "trip_id": trip_id,
                    "owner_id": owner_id,
                    "ref": str(candidate["ref"]),
                    "active": bool(candidate.get("active", True)),
                },
            )
        for leg in legs:
            observed = _parse_dt(leg.get("observed_at"), _now(runtime).tzinfo)
            conn.execute(
                text(
                    """
                    INSERT INTO app.route_legs (
                      environment, trip_id, owner_id, origin_ref, destination_ref,
                      seconds, status, distance_m, observed_at, provider
                    ) VALUES (
                      :environment, :trip_id, :owner_id, :origin_ref, :destination_ref,
                      :seconds, :status, :distance_m, :observed_at, :provider
                    )
                    ON CONFLICT (environment, trip_id, origin_ref, destination_ref) DO UPDATE SET
                      owner_id = EXCLUDED.owner_id, seconds = EXCLUDED.seconds, status = EXCLUDED.status,
                      distance_m = EXCLUDED.distance_m, observed_at = EXCLUDED.observed_at, provider = EXCLUDED.provider
                    """
                ),
                {
                    "environment": runtime.environment,
                    "trip_id": trip_id,
                    "owner_id": owner_id,
                    "origin_ref": str(leg["origin_ref"]),
                    "destination_ref": str(leg["destination_ref"]),
                    "seconds": None if leg.get("seconds") is None else int(leg["seconds"]),
                    "status": str(leg.get("status") or "ok"),
                    "distance_m": None if leg.get("distance_m") is None else int(leg["distance_m"]),
                    "observed_at": observed,
                    "provider": str(leg.get("provider") or "fixture"),
                },
            )
    if getattr(runtime, "redis", None) is not None:
        try:
            from app.services.cache import redis_ready

            if redis_ready(runtime.redis):
                for key in runtime.redis.scan_iter(match=f"tm:v5:{runtime.environment}:tool:*"):
                    runtime.redis.delete(key)
        except Exception:
            pass
    return {"status": "seeded", "candidates": len(candidates), "legs": len(legs)}


def read_context(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID) -> dict | None:
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text(
                """
                SELECT origin_ref, origin_label, destination_ref, destination_label, provider
                FROM app.trip_route_context
                WHERE environment = :environment AND trip_id = :trip_id
                """
            ),
            {"environment": runtime.environment, "trip_id": trip_id},
        ).mappings().first()
    return None if row is None else dict(row)


def read_candidates(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID) -> list[dict]:
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                """
                SELECT ref, label, tags, stay_min
                FROM app.route_candidates
                WHERE environment = :environment AND trip_id = :trip_id AND active = true
                ORDER BY ref
                """
            ),
            {"environment": runtime.environment, "trip_id": trip_id},
        ).mappings().all()
    return [
        {
            "ref": row["ref"],
            "label": row["label"],
            "tags": list(row["tags"] or []),
            "stay_min": int(row["stay_min"]),
        }
        for row in rows
    ]


def _leg(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, origin: str, destination: str, expected_provider: str, bucket: str) -> dict:
    params = {
        "trip_id": str(trip_id),
        "origin_ref": origin,
        "destination_ref": destination,
        "mode": "walking",
        "query_bucket": bucket,
    }
    try:
        result = lookup(
            runtime,
            owner_id,
            {"operation": "walking", "params": params},
            f"r9-walk-{uuid.uuid4().hex}",
        )
    except Exception as exc:
        return {"ok": False, "reason": "route_unverified", "error": type(exc).__name__, "raw_status": "error"}
    raw_status = str(result.get("status") or "unavailable")
    scope = result.get("query_scope") or {}
    direction_ok = (
        str(scope.get("trip_id") or "") == str(trip_id)
        and str(scope.get("origin_ref") or "") == origin
        and str(scope.get("destination_ref") or "") == destination
        and str(scope.get("mode") or "walking") == "walking"
    )
    raw_provider = str(result.get("provider") or "")
    expected_raw = "fixture_map" if expected_provider == "fixture" else "amap"
    items = result.get("items") or []
    item = items[0] if len(items) == 1 and isinstance(items[0], dict) else {}
    seconds = item.get("duration_s")
    observed = _parse_dt(result.get("observed_at"), _now(runtime).tzinfo)
    source_ref = str(result.get("source_ref") or "")
    item_direction_ok = True
    if item.get("origin_ref") is not None and str(item.get("origin_ref")) != origin:
        item_direction_ok = False
    if item.get("destination_ref") is not None and str(item.get("destination_ref")) != destination:
        item_direction_ok = False
    valid = (
        raw_status == "ok"
        and direction_ok
        and item_direction_ok
        and raw_provider == expected_raw
        and type(seconds) is int
        and seconds > 0
        and observed is not None
        and bool(source_ref.strip())
    )
    leg_payload = {
        "origin": origin,
        "destination": destination,
        "seconds": seconds if type(seconds) is int else 0,
        "status": "ok" if raw_status == "ok" else raw_status,
        "observed_at": observed,
        "source_ref": source_ref,
        "provider": expected_provider if raw_provider in {expected_raw, expected_provider} else raw_provider,
    }
    return {
        "ok": valid,
        "reason": "ok" if valid else ("route_unverified" if raw_status == "ok" else "route_unverified"),
        "raw_status": raw_status,
        "provider_raw": raw_provider,
        "distance_m": item.get("distance_m"),
        "warnings": list(result.get("warnings") or []),
        "leg": leg_payload,
        "direction_ok": direction_ok and item_direction_ok,
    }


def _tag_matches(tags: tuple[str, ...], interest: str | None) -> tuple[str, ...]:
    if not interest:
        return tags
    expanded = list(tags)
    for tag in tags:
        if tag and (tag in interest or interest in tag):
            expanded.append(interest)
            break
    return tuple(dict.fromkeys(expanded))


def _fmt_min(seconds: int) -> str:
    if seconds % 60 == 0:
        return f"{seconds // 60} 分钟"
    return f"{seconds // 60} 分 {seconds % 60} 秒"


def _fmt_slack(seconds: int) -> str:
    if seconds % 60 == 0:
        return f"{seconds // 60} 分钟"
    return f"{seconds // 60} 分 {seconds % 60} 秒"


def _fmt_clock(moment: datetime, with_seconds: bool = False) -> str:
    return moment.strftime("%H:%M:%S" if with_seconds or moment.second else "%H:%M")


def _headline(item: dict, basis: dict, *, interest: str | None) -> str:
    """首句先给结论；只留首选关键数字和未知，对比与取舍放进「为什么选这里」折叠。"""
    label = item["label"]
    walk = item["walking_seconds"]
    outbound = basis["outbound_seconds"]
    onward = basis["onward_seconds"]
    arrival = _fmt_clock(datetime.fromisoformat(item["arrival"]))
    stay = item["stay_min"]
    destination = basis.get("destination_label") or "返程点"
    prefix = f"按这次最多走 {basis['walk_min']} 分钟来选，" if basis.get("current_walk_max_min") is not None else ""
    lead = f"你想拍{interest}，" if interest and item.get("matches_interest") else ""
    if stay == 30:
        stay_phrase = "拍半小时" if interest else "留半小时"
    else:
        stay_phrase = f"留 {stay} 分钟"
    line = (
        f"{prefix}我会选{label}。{lead}去程 {_fmt_min(outbound)}，{stay_phrase}，再走 {_fmt_min(onward)}，"
        f"{arrival} 到{destination}。两段共走 {_fmt_min(walk)}，留 {basis['buffer_min']} 分钟缓冲，"
        f"还余 {_fmt_slack(item['slack_seconds'])}。"
    )
    if basis.get("current_walk_max_min") is not None and interest and not item.get("matches_interest"):
        line += f"给定路线中没有同时满足 {basis['walk_min']} 分钟和{interest}偏好的地点，取舍见「为什么选这里」。"
    line += "地图未提供营业信息，无法确认是否营业；以上只是建议，行程未改。"
    return line

def _explain(item: dict, basis: dict, *, interest: str | None, skipped_by_stop: dict) -> str:
    label = item["label"]
    walk = item["walking_seconds"]
    outbound = basis["outbound_seconds"]
    onward = basis["onward_seconds"]
    arrival = _fmt_clock(datetime.fromisoformat(item["arrival"]))
    stay = item["stay_min"]
    stay_phrase = f"留 {stay} 分钟" if stay != 30 else "留半小时"
    prefix = f"本次只按最多走 {basis['walk_min']} 分钟筛选。" if basis.get("current_walk_max_min") is not None else ""
    if item.get("matches_interest"):
        lead = f"你想拍{basis.get('interest') or ''}，"
    else:
        lead = ""
    parts = [
        f"{prefix}我会选{label}。{lead}走过去 {_fmt_min(outbound)}，{stay_phrase}，再走 {_fmt_min(onward)}，",
        f"约 {arrival} 到{basis.get('destination_label') or '返程点'}。",
        f"两段共走 {_fmt_min(walk)}，留出 {basis['buffer_min']} 分钟缓冲，还余 {_fmt_slack(item['slack_seconds'])}。",
    ]
    if interest and not item.get("matches_interest"):
        others = [
            row_label
            for ref, row_label in skipped_by_stop.items()
            if skipped_by_stop.get(ref) == "return_conflict"
        ]
        if basis.get("current_walk_max_min") is not None and skipped_by_stop:
            parts.append(f"给定路线中没有同时满足 {basis['walk_min']} 分钟和{interest}偏好的地点。")
        else:
            parts.append(f"这条不靠{interest}偏好入选；按已核实的步行时长和余量排序。")
    parts.append("地图未提供营业信息，我不能确认它此刻是否正在营业。以上只是建议，行程未改。")
    return "".join(parts)


def plan_route(
    runtime,
    owner_id: uuid.UUID,
    trip_id: uuid.UUID,
    *,
    start: datetime,
    locked_at: datetime,
    buffer_min: int,
    as_of: datetime | None = None,
    ttl: timedelta = ROUTE_TTL,
    current_walk_max_min: int | None = None,
    current_interest: str | None = None,
    purpose: str = "route_recommendation",
    include_model_only: bool = True,
) -> dict:
    """只读推荐。所有硬限制用秒计算，返回来源和解释依据。"""
    moment = as_of or _now(runtime)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_now(runtime).tzinfo)
    context = read_context(runtime, owner_id, trip_id)
    if context is None:
        return {
            "status": "need_route",
            "message": "还没有这趟旅行的当前位置和返程地点数据，无法核实路线。",
            "choices": [],
            "skipped": [],
            "read_only": True,
            "plan_changed": False,
        }
    retrieved_bundle = retrieve_preferences(runtime, owner_id, trip_id, purpose=purpose)
    items = retrieved_bundle["items"]
    if not include_model_only:
        items = [item for item in items if item.get("allow_model")]
    active_versions = {item["ref"]: item["version"] for item in items}
    scope = Scope(str(owner_id), str(trip_id))
    retrieved = [
        Preference(
            ref=item["ref"],
            scope=scope,
            key=item["key"],
            value=int(item["value"]) if item["key"] == "walk_max_min" else item["value"],
            version=int(item["version"]),
            usable=bool(item.get("allow_model", True) and item["ref"] in active_versions),
        )
        for item in items
    ]
    # 当前明确要求优先；不写入持久偏好。
    override_walk = current_walk_max_min
    if override_walk is not None:
        if type(override_walk) is not int or override_walk <= 0:
            raise TripError(422, "INVALID_INPUT")
    override_interest = current_interest.strip() if isinstance(current_interest, str) and current_interest.strip() else None
    effective_interest = override_interest
    if effective_interest is None:
        effective_interest = next((item["value"] for item in items if item["key"] == "interest"), None)
    query = Query(
        scope=scope,
        start=start,
        locked_at=locked_at,
        origin=context["origin_ref"],
        destination=context["destination_ref"],
        buffer_min=int(buffer_min),
        current_walk_max_min=override_walk,
        current_interest=override_interest,
    )
    expected_provider = "amap" if runtime.profile == "live" else "fixture"
    candidates_raw = read_candidates(runtime, owner_id, trip_id)
    bucket = moment.isoformat()
    stops = []
    leg_results: dict[tuple[str, str], dict] = {}
    for candidate in candidates_raw:
        a = _leg(runtime, owner_id, trip_id, context["origin_ref"], candidate["ref"], expected_provider, bucket)
        b = _leg(runtime, owner_id, trip_id, candidate["ref"], context["destination_ref"], expected_provider, bucket)
        leg_results[(candidate["ref"], "outbound")] = a
        leg_results[(candidate["ref"], "onward")] = b
        outbound = Leg(**a["leg"]) if a["ok"] else None
        onward = Leg(**b["leg"]) if b["ok"] else None
        tags = _tag_matches(tuple(candidate["tags"]), effective_interest)
        stops.append(
            Stop(
                ref=candidate["ref"],
                label=candidate["label"],
                tags=tags,
                stay_min=int(candidate["stay_min"]),
                outbound=outbound,
                onward=onward,
            )
        )
    try:
        computed = compute_recommend(
            query,
            retrieved,
            active_versions,
            stops,
            as_of=moment,
            ttl=ttl,
            provider=expected_provider,
        )
    except ValueError as exc:
        code = "INVALID_WINDOW" if "window" in str(exc) else "INVALID_INPUT"
        return {
            "status": "conflict",
            "reason": code,
            "message": "当前时间或返程窗口不合法，没有做路线推荐。" if code == "INVALID_WINDOW" else "偏好或候选数据不合法，没有做路线推荐。",
            "choices": [],
            "skipped": [],
            "read_only": True,
            "plan_changed": False,
        }
    if computed["status"] == "ask":
        slot = computed.get("slot")
        label = "两段最多步行分钟数" if slot == "walk_max_min" else "兴趣偏好"
        return {
            "status": "ask",
            "slot": slot,
            "message": f"关于{label}有互相矛盾的已保存版本，我还不能确定用哪条。你想按哪一条来？",
            "choices": [],
            "skipped": [],
            "retrieval": retrieved_bundle["retrieval"],
            "read_only": True,
            "plan_changed": False,
        }
    by_ref = {candidate["ref"]: candidate for candidate in candidates_raw}
    skipped_by_stop = {}
    skipped_out = []
    for ref, reason in computed.get("skipped") or []:
        skipped_by_stop[ref] = reason
        skipped_out.append({"stop": ref, "label": by_ref.get(ref, {}).get("label", ref), "reason": reason})
    pref_by_ref = {item["ref"]: item for item in items}
    choices = []
    for item in computed.get("choices") or []:
        ref = item["stop"]
        a = leg_results.get((ref, "outbound")) or {}
        b = leg_results.get((ref, "onward")) or {}
        a_leg = a.get("leg") or {}
        b_leg = b.get("leg") or {}
        basis = {
            "used_preferences": [
                {
                    "ref": pref_ref,
                    "key": pref_by_ref[pref_ref]["key"],
                    "value": pref_by_ref[pref_ref]["value"],
                    "version": pref_by_ref[pref_ref]["version"],
                    "scope": pref_by_ref[pref_ref]["scope"],
                    "source_ref": pref_by_ref[pref_ref]["source_ref"],
                }
                for pref_ref in computed.get("preference_refs") or []
                if pref_ref in pref_by_ref
            ],
            "walk_min": computed.get("max_walk_min"),
            "interest": effective_interest,
            "current_walk_max_min": override_walk,
            "current_interest": override_interest,
            "match_interest": bool(item.get("matches_interest")),
            "walking_seconds": item.get("walking_seconds"),
            "outbound_seconds": a_leg.get("seconds"),
            "onward_seconds": b_leg.get("seconds"),
            "stay_min": item.get("stay_min"),
            "arrival": item.get("arrival"),
            "slack_seconds": item.get("slack_seconds"),
            "buffer_min": int(buffer_min),
            "locked_at": computed.get("locked_at"),
            "origin_ref": context["origin_ref"],
            "origin_label": context.get("origin_label") or context["origin_ref"],
            "destination_ref": context["destination_ref"],
            "destination_label": context.get("destination_label") or context["destination_ref"],
            "routes": [
                {
                    "direction": "outbound",
                    "origin": context["origin_ref"],
                    "destination": ref,
                    "seconds": a_leg.get("seconds"),
                    "source_ref": a_leg.get("source_ref"),
                    "observed_at": None if a_leg.get("observed_at") is None else a_leg["observed_at"].isoformat(),
                    "provider": a_leg.get("provider"),
                    "provider_raw": a.get("provider_raw"),
                    "distance_m": a.get("distance_m"),
                    "warnings": a.get("warnings") or [],
                },
                {
                    "direction": "onward",
                    "origin": ref,
                    "destination": context["destination_ref"],
                    "seconds": b_leg.get("seconds"),
                    "source_ref": b_leg.get("source_ref"),
                    "observed_at": None if b_leg.get("observed_at") is None else b_leg["observed_at"].isoformat(),
                    "provider": b_leg.get("provider"),
                    "provider_raw": b.get("provider_raw"),
                    "distance_m": b.get("distance_m"),
                    "warnings": b.get("warnings") or [],
                },
            ],
            "open_hours": None,
            "open_hours_note": "地图未提供营业信息，不判断是否正在营业。",
            "read_only": True,
        }
        choice_view = {**item, "label": by_ref.get(ref, {}).get("label", item["label"]), "arrival": item["arrival"], "walking_seconds": item["walking_seconds"], "stay_min": item["stay_min"], "matches_interest": item.get("matches_interest")}
        explanation = _explain(
            choice_view,
            basis,
            interest=effective_interest,
            skipped_by_stop=skipped_by_stop,
        )
        headline = _headline(choice_view, basis, interest=effective_interest)
        notes = []
        deadline = locked_at - timedelta(minutes=buffer_min)
        for skipped in skipped_out:
            s_ref = skipped["stop"]
            s_reason = skipped["reason"]
            s_label = skipped["label"]
            if s_reason == "over_walk_limit":
                a_sec = (leg_results.get((s_ref, "outbound")) or {}).get("leg", {}).get("seconds")
                b_sec = (leg_results.get((s_ref, "onward")) or {}).get("leg", {}).get("seconds")
                if type(a_sec) is int and type(b_sec) is int:
                    notes.append(f"{s_label}两段共走 {_fmt_min(a_sec + b_sec)}，超过本次步行上限 {basis['walk_min']} 分钟")
                else:
                    notes.append(f"{s_label}两段步行超过上限")
            elif s_reason == "return_conflict":
                a_sec = (leg_results.get((s_ref, "outbound")) or {}).get("leg", {}).get("seconds")
                b_sec = (leg_results.get((s_ref, "onward")) or {}).get("leg", {}).get("seconds")
                stay = (by_ref.get(s_ref) or {}).get("stay_min")
                if type(a_sec) is int and type(b_sec) is int and type(stay) is int:
                    arrival_at = start + timedelta(seconds=a_sec + b_sec, minutes=stay)
                    notes.append(f"{s_label}预计 {_fmt_clock(arrival_at)} 到站，超过最迟到站时刻 {_fmt_clock(deadline)}")
                else:
                    notes.append(f"{s_label}赶不上最晚到站时刻")
            elif s_reason == "route_unverified":
                notes.append(f"{s_label}的路线无法核实")
        if notes:
            explanation = explanation.replace("地图未提供营业信息", f"未选：{'；'.join(notes)}。地图未提供营业信息", 1)
        choices.append(
            {
                "stop": ref,
                "label": by_ref.get(ref, {}).get("label", item["label"]),
                "tags": by_ref.get(ref, {}).get("tags", []),
                "matches_interest": bool(item.get("matches_interest")),
                "walking_seconds": item["walking_seconds"],
                "walk_min": ceil(item["walking_seconds"] / 60),
                "stay_min": item["stay_min"],
                "arrival": item["arrival"],
                "slack_seconds": item["slack_seconds"],
                "routes": item.get("routes") or [],
                "basis": basis,
                "headline": headline,
                "explanation": explanation,
            }
        )
    status = computed["status"]
    why = ""
    if status == "ok":
        message = choices[0]["headline"] if choices else ""
        why = choices[0]["explanation"] if choices else ""
        if len(choices) > 1:
            others = "另外还可考虑" + "、".join(
                f"{row['label']}（两段共走 {_fmt_min(row['walking_seconds'])}，余 {_fmt_slack(row['slack_seconds'])}）"
                for row in choices[1:]
            ) + "。"
            why = why.replace("地图未提供营业信息", others + "地图未提供营业信息", 1)
        if "未选：" in why or effective_interest:
            # 详情明确给出偏好与限制取舍，不把完整计算塞回首条回复。
            pass
    elif status == "need_route":
        message = "两段步行路线暂时无法核实，不能按零分钟补算，也无法确定是否来得及。行程未改。"
    else:
        reason_text = []
        for row in skipped_out:
            reason_text.append(
                f"{row['label']}："
                + {
                    "over_walk_limit": "两段步行超过上限",
                    "return_conflict": "赶不上最晚到站时刻",
                    "route_unverified": "路线无法核实",
                }.get(row["reason"], row["reason"])
            )
        detail = "；".join(reason_text)
        message = "给定候选里没有同时满足限制且来得及的地点。" + (f"（{detail}）" if detail else "") + "行程未改。"
        why = message
    return {
        "status": status,
        "message": message,
        "headline": message,
        "why": why,
        "choices": choices,
        "skipped": skipped_out,
        "preference_refs": computed.get("preference_refs") or [],
        "preferences": items,
        "retrieval": retrieved_bundle["retrieval"],
        "max_walk_min": computed.get("max_walk_min"),
        "locked_at": computed.get("locked_at"),
        "buffer_min": int(buffer_min),
        "origin": context["origin_ref"],
        "destination": context["destination_ref"],
        "provider": expected_provider,
        "read_only": True,
        "plan_changed": False,
        "no_overclaim": True,
    }
