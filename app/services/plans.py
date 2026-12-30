"""行程版本提交。只有这里能在一笔事务里写入新版本。"""
import json  # 计划和差异按 JSON 入库
import uuid  # 事件和版本相关编号
from datetime import datetime, timezone  # 决定时间

from sqlalchemy import text  # 读写版本、提案和事实

from app.agents.planner.validator import summarize_plan  # 提交前再算一次费用
from app.services.trips import TripError, bind_user, request_hash  # 行级安全、错误和幂等指纹

PLAN_SCOPE = "plan.seed"  # 初始计划幂等范围
DECIDE_SCOPE = "proposal.decide"  # 确认提案幂等范围
EVENT_SCOPE = "trip.event"  # 到访事件幂等范围
EXPENSE_SCOPE = "trip.expense"  # 实付幂等范围


def _paid_map(conn, environment: str, trip_id: uuid.UUID) -> dict[int, dict]:
    """作用：读取这趟旅行已记录的实付。
    输入：conn、environment、trip_id。
    输出：slot 到实付记录的字典。
    """
    rows = conn.execute(
        text(
            """
            SELECT slot, amount_fen, refund_status FROM app.trip_expenses
            -- 同一费用行以后写的实付为准
            WHERE environment = :environment AND trip_id = :trip_id AND slot IS NOT NULL
            ORDER BY created_at
            """
        ),
        {"environment": environment, "trip_id": trip_id},
    ).mappings().all()
    paid = {}  # 汇总结果
    for row in rows:
        paid[int(row["slot"])] = {"amount_fen": int(row["amount_fen"]), "refund_status": row["refund_status"]}  # 后写覆盖
    return paid  # 给费用汇总使用


def read_plan(engine, owner_id: uuid.UUID, environment: str, trip_id: uuid.UUID) -> dict | None:
    """作用：读取当前正式计划。
    输入：engine、owner_id、environment、trip_id。
    输出：计划字典。还没有版本时为空。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)  # 只能读自己的版本
        row = conn.execute(
            text(
                """
                SELECT revision, status, known_fen, unknown_slots, remaining_fen, payload
                FROM app.plan_versions
                -- 取最高正式版本
                WHERE environment = :environment AND trip_id = :trip_id
                ORDER BY revision DESC
                LIMIT 1
                """
            ),
            {"environment": environment, "trip_id": trip_id},
        ).mappings().first()
    if row is None:
        return None  # 尚未建立计划
    payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])  # 兼容驱动返回
    return {
        "trip_id": str(trip_id),
        "revision": int(row["revision"]),
        "status": row["status"],
        "known_fen": int(row["known_fen"]),
        "unknown_slots": row["unknown_slots"],
        "remaining_fen": row["remaining_fen"],
        "plan": payload,
    }  # 不含他人数据


def save_initial_plan(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, key: str, plan: dict) -> dict:
    """作用：为还没有版本的旅行写入第 1 版正式计划。
    输入：runtime、owner_id、trip_id、幂等键、plan。
    输出：当前计划。已有版本时拒绝覆盖。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")  # 写计划必须能重放
    digest = request_hash(plan)  # 同一键必须配同一正文
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 绑定当前用户
        existing = conn.execute(
            text("SELECT result_ref, request_hash FROM app.idempotency WHERE scope = :scope AND key = :key"),
            {"scope": PLAN_SCOPE, "key": key},
        ).first()  # 查是否重放
        if existing is not None:
            if existing[1] != digest:
                raise TripError(409, "IDEMPOTENCY_MISMATCH")  # 同键异文
            current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)  # 读回已写入版本
            if current is None:
                raise TripError(409, "VERSION_CONFLICT")  # 幂等记录在但版本丢失
            return current  # 重放
        trip = conn.execute(text("SELECT id FROM app.trips WHERE id = :id"), {"id": trip_id}).first()  # 旅行必须属于自己
        if trip is None:
            raise TripError(404, "NOT_FOUND")  # 别人的旅行当作不存在
        current = conn.execute(
            text("SELECT revision FROM app.plan_versions WHERE trip_id = :trip_id LIMIT 1"),
            {"trip_id": trip_id},
        ).first()  # 是否已有版本
        if current is not None:
            raise TripError(409, "VERSION_CONFLICT")  # 第 1 版只能写一次
        money = summarize_plan(plan)  # 初始费用
        conn.execute(
            text(
                """
                INSERT INTO app.plan_versions (
                  environment, trip_id, revision, owner_id, status, known_fen, unknown_slots, remaining_fen, payload
                )
                -- 第 1 版直接作为已确认计划，后续改动必须走提案
                VALUES (
                  :environment, :trip_id, 1, :owner_id, 'confirmed', :known_fen, CAST(:unknown AS jsonb), :remaining, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "environment": runtime.environment,
                "trip_id": trip_id,
                "owner_id": owner_id,
                "known_fen": money["known_fen"],
                "unknown": json.dumps(money["unknown_slots"]),
                "remaining": money["remaining_fen"],
                "payload": json.dumps(plan, ensure_ascii=False),
            },
        )
        conn.execute(
            text("UPDATE app.trips SET status = 'planned', revision = 1 WHERE id = :id"),
            {"id": trip_id},
        )  # 旅行进入已规划
        conn.execute(
            text(
                """
                INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                VALUES (:environment, :id, :owner_id, :scope, :key, :request_hash, :result_ref)
                """
            ),
            {
                "environment": runtime.environment,
                "id": uuid.uuid4(),
                "owner_id": owner_id,
                "scope": PLAN_SCOPE,
                "key": key,
                "request_hash": digest,
                "result_ref": trip_id,
            },
        )  # 记下幂等结果
    saved = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)  # 读回
    return saved  # 给接口返回


def _clock_now(runtime) -> datetime:
    now = datetime.now(timezone.utc)
    clock = getattr(runtime, "clock", None)
    if clock is not None:
        now = clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        else:
            now = now.astimezone(timezone.utc)
    return now


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _timing_payload(result: dict) -> dict:
    return {
        "verdict": result.get("verdict"),
        "policy": result.get("policy") or "strict",
        "conflicts": result.get("conflicts") or [],
        "unverified_edges": result.get("unverified_edges") or [],
        "evidence": result.get("evidence") or [],
        "evidence_expires_at": result.get("evidence_expires_at") or "",
        "options": result.get("options") or [],
        "affected": result.get("affected") or [],
        "input_errors": result.get("input_errors") or [],
        "legacy_mode": bool(result.get("legacy_mode")),
        "lodging_stays": result.get("lodging_stays") or [],
    }


def _evidence_signature(timing: dict) -> tuple:
    rows = []
    for item in timing.get("evidence") or []:
        if not isinstance(item, dict):
            continue
        rows.append((
            str(item.get("from_id") or ""),
            str(item.get("to_id") or ""),
            item.get("duration_s"),
        ))
    return tuple(sorted(rows, key=lambda row: (row[0], row[1], str(row[2]))))


def _refresh_expired_evidence(runtime, owner_id: uuid.UUID, proposal_id: uuid.UUID, preview_ref: str, now: datetime) -> None:
    """确认前若路程证据已被刷新过，事务外重新取证并复验；通过则延长证据，否则撤销旧提案可确认资格。"""
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text(
                """
                SELECT id, trip_id, base_revision, status, preview_ref, payload, expires_at
                FROM app.plan_proposals
                WHERE id = :id
                """
            ),
            {"id": proposal_id},
        ).mappings().first()
    if row is None or row["status"] != "needs_confirmation" or row["preview_ref"] != preview_ref:
        return
    expires = row["expires_at"]
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires is not None and now > expires:
        return  # 提案本身过期由主流程返回 PROPOSAL_EXPIRED
    payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"] or "{}")
    if not isinstance(payload, dict):
        return
    timing = payload.get("timing") if isinstance(payload.get("timing"), dict) else {}
    if timing.get("verdict") not in {None, "timing_ok"}:
        return
    evidence_expires = _parse_dt(timing.get("evidence_expires_at"))
    if evidence_expires is None or now <= evidence_expires:
        return  # 证据仍有效，沿用常规事务内检查
    current = read_plan(runtime.engine, owner_id, runtime.environment, row["trip_id"])
    if current is None or int(current["revision"]) != int(row["base_revision"]):
        return  # 版本变化交给主流程返回冲突
    goal = payload.get("goal") if isinstance(payload.get("goal"), dict) else {}
    from app.agents.planner.itinerary_check import apply_goal_to_plan

    refreshed = apply_goal_to_plan(
        runtime,
        owner_id,
        row["trip_id"],
        current["plan"],
        goal,
        now=now,
    )
    refreshed_timing = _timing_payload(refreshed)
    refreshed_verdict = str(refreshed.get("verdict") or "timing_ok")
    candidate_changed = refreshed.get("candidate") != payload.get("candidate")
    evidence_changed = _evidence_signature(refreshed_timing) != _evidence_signature(timing)
    old_reasons = [str(item) for item in (payload.get("reasons") or [])]
    timing_reasons = [str(item.get("code")) for item in (refreshed_timing.get("conflicts") or []) if item.get("code")]
    timing_reasons.extend(str(item.get("code")) for item in (refreshed_timing.get("input_errors") or []) if item.get("code"))
    reasons = list(dict.fromkeys([*timing_reasons, *old_reasons]))
    if refreshed_verdict != "timing_ok" or candidate_changed or evidence_changed:
        new_status = "incomplete" if refreshed_verdict in {"unverified", "needs_input"} else "conflict"
        new_payload = dict(payload)
        new_payload["timing"] = refreshed_timing
        new_payload["reasons"] = reasons
        new_payload["refreshed"] = {
            "reason": "infeasible" if refreshed_verdict != "timing_ok" else "changed",
            "verdict": refreshed_verdict,
            "candidate_changed": bool(candidate_changed),
            "evidence_changed": bool(evidence_changed),
            "options": refreshed_timing.get("options") or [],
        }
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            locked = conn.execute(
                text(
                    """
                    SELECT status, preview_ref FROM app.plan_proposals
                    WHERE id = :id FOR UPDATE
                    """
                ),
                {"id": proposal_id},
            ).mappings().first()
            if locked is None or locked["status"] != "needs_confirmation" or locked["preview_ref"] != preview_ref:
                raise TripError(409, "PROPOSAL_CLOSED")
            conn.execute(
                text(
                    """
                    UPDATE app.plan_proposals
                    SET status = :status, payload = CAST(:payload AS jsonb)
                    WHERE id = :id
                    """
                ),
                {"status": new_status, "payload": json.dumps(new_payload, ensure_ascii=False), "id": proposal_id},
            )
        details = {
            "reason": new_payload["refreshed"]["reason"],
            "verdict": refreshed_verdict,
            "candidate_changed": bool(candidate_changed),
            "evidence_changed": bool(evidence_changed),
            "timing": refreshed_timing,
            "options": refreshed_timing.get("options") or [],
            "conflicts": refreshed_timing.get("conflicts") or [],
        }
        if refreshed_verdict != "timing_ok":
            raise TripError(409, "EVIDENCE_EXPIRED", details=details)
        raise TripError(409, "EVIDENCE_REFRESHED", details=details)
    # 复验仍可行且候选与关键约束未变：仅更新证据有效期，可继续确认。
    new_payload = dict(payload)
    new_payload["timing"] = refreshed_timing
    new_payload["reasons"] = reasons
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        locked = conn.execute(
            text(
                """
                SELECT status, preview_ref FROM app.plan_proposals
                WHERE id = :id FOR UPDATE
                """
            ),
            {"id": proposal_id},
        ).mappings().first()
        if locked is None or locked["status"] != "needs_confirmation" or locked["preview_ref"] != preview_ref:
            raise TripError(409, "PROPOSAL_CLOSED")
        conn.execute(
            text("UPDATE app.plan_proposals SET payload = CAST(:payload AS jsonb) WHERE id = :id"),
            {"payload": json.dumps(new_payload, ensure_ascii=False), "id": proposal_id},
        )


def commit_decision(runtime, owner_id: uuid.UUID, proposal_id: uuid.UUID, key: str, decision: str, base_revision: int, preview_ref: str, if_match: str | None) -> dict:
    """作用：接受或拒绝提案。接受时原子写入新版本。
    输入：runtime、owner_id、proposal_id、幂等键、决定、基础版本、预览摘要、If-Match。
    输出：决定结果。版本不符时抛出 409 或 412。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")  # 确认必须能重放
    if decision not in {"accept", "reject"}:
        raise TripError(422, "INVALID_INPUT")  # 只接受这两种决定
    if decision == "accept":
        _refresh_expired_evidence(runtime, owner_id, proposal_id, preview_ref, _clock_now(runtime))
    body = {"decision": decision, "base_revision": base_revision, "preview_ref": preview_ref}  # 幂等正文
    digest = request_hash(body)  # 指纹
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 当前用户
        existing = conn.execute(
            text("SELECT request_hash, result_ref FROM app.idempotency WHERE scope = :scope AND key = :key"),
            {"scope": DECIDE_SCOPE, "key": key},
        ).first()  # 是否重放
        if existing is not None:
            if existing[0] != digest:
                raise TripError(409, "IDEMPOTENCY_MISMATCH")  # 同键异文
            proposal = conn.execute(
                text("SELECT trip_id, status FROM app.plan_proposals WHERE id = :id"),
                {"id": proposal_id},
            ).mappings().first()  # 读回提案
            if proposal is None:
                raise TripError(404, "NOT_FOUND")  # 提案不存在
            plan = read_plan(runtime.engine, owner_id, runtime.environment, proposal["trip_id"])  # 当前计划
            return {
                "status": "ok",
                "decision": decision,
                "trip_id": str(proposal["trip_id"]),
                "revision": plan["revision"] if plan else base_revision,
                "known_fen": plan["known_fen"] if plan else None,
                "unknown_slots": plan["unknown_slots"] if plan else [],
                "remaining_fen": plan["remaining_fen"] if plan else None,
            }  # 重放不产生新版本
        hint = conn.execute(
            text("SELECT trip_id FROM app.plan_proposals WHERE id = :id"),
            {"id": proposal_id},
        ).mappings().first()
        if hint is None:
            raise TripError(404, "NOT_FOUND")  # 看不见
        # 同一旅行的决定先锁旅行行，再锁提案并读当前版本，避免不同提案各锁一行后撞版。
        locked_trip = conn.execute(
            text("SELECT id FROM app.trips WHERE id = :id FOR UPDATE"),
            {"id": hint["trip_id"]},
        ).first()
        if locked_trip is None:
            raise TripError(404, "NOT_FOUND")
        proposal = conn.execute(
            text(
                """
                SELECT id, trip_id, base_revision, status, preview_ref, payload, expires_at, after_fen
                FROM app.plan_proposals
                -- 锁住提案，避免两端同时确认
                WHERE id = :id
                FOR UPDATE
                """
            ),
            {"id": proposal_id},
        ).mappings().first()
        if proposal is None:
            raise TripError(404, "NOT_FOUND")  # 看不见
        if proposal["status"] == "accepted" and decision == "accept":
            plan = read_plan(runtime.engine, owner_id, runtime.environment, proposal["trip_id"])  # 已经确认过
            return {
                "status": "ok",
                "decision": "accept",
                "trip_id": str(proposal["trip_id"]),
                "revision": plan["revision"],
                "known_fen": plan["known_fen"],
                "unknown_slots": plan["unknown_slots"],
                "remaining_fen": plan["remaining_fen"],
            }  # 第二次确认返回同一结果
        if proposal["status"] != "needs_confirmation":
            raise TripError(409, "PROPOSAL_CLOSED")  # 冲突提案或已拒绝不能再提交
        now = datetime.now(timezone.utc)  # 用 UTC 比较失效
        clock = getattr(runtime, "clock", None)  # 测试可注入时钟
        if clock is not None:
            now = clock()  # 冻结时刻
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)  # 补时区
        expires = proposal["expires_at"]  # 失效时刻
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)  # 补时区
        if now > expires:
            raise TripError(409, "PROPOSAL_EXPIRED")  # 过期不能提交
        if proposal["preview_ref"] != preview_ref:
            raise TripError(409, "PREVIEW_MISMATCH")  # 客户端不能换一份预览
        current = conn.execute(
            text(
                """
                SELECT revision, payload FROM app.plan_versions
                -- 锁住当前版本
                WHERE trip_id = :trip_id
                ORDER BY revision DESC
                LIMIT 1
                FOR UPDATE
                """
            ),
            {"trip_id": proposal["trip_id"]},
        ).mappings().first()
        if current is None:
            raise TripError(409, "VERSION_CONFLICT")  # 没有基础版本
        current_rev = int(current["revision"])  # 当前正式版本
        match = (if_match or "").strip().strip('"')  # 去掉 ETag 引号
        if not match:
            raise TripError(412, "PRECONDITION")  # 缺少 If-Match
        if match != str(current_rev) or int(base_revision) != current_rev or int(proposal["base_revision"]) != current_rev:
            if match != str(current_rev):
                raise TripError(412, "PRECONDITION")  # If-Match 不满足
            raise TripError(409, "VERSION_CONFLICT")  # 业务版本不符
        if decision == "reject":
            conn.execute(
                text("UPDATE app.plan_proposals SET status = 'rejected', decided_at = :moment WHERE id = :id"),
                {"moment": now, "id": proposal_id},
            )  # 拒绝不改计划
            conn.execute(
                text(
                    """
                    INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                    VALUES (:environment, :id, :owner_id, :scope, :key, :request_hash, :result_ref)
                    """
                ),
                {
                    "environment": runtime.environment,
                    "id": uuid.uuid4(),
                    "owner_id": owner_id,
                    "scope": DECIDE_SCOPE,
                    "key": key,
                    "request_hash": digest,
                    "result_ref": proposal_id,
                },
            )  # 拒绝也可重放
            plan = read_plan(runtime.engine, owner_id, runtime.environment, proposal["trip_id"])  # 旧计划
            return {
                "status": "ok",
                "decision": "reject",
                "trip_id": str(proposal["trip_id"]),
                "revision": plan["revision"],
                "known_fen": plan["known_fen"],
                "unknown_slots": plan["unknown_slots"],
                "remaining_fen": plan["remaining_fen"],
            }  # 版本不变
        payload = proposal["payload"] if isinstance(proposal["payload"], dict) else json.loads(proposal["payload"])  # 提案内容
        timing = payload.get("timing") if isinstance(payload.get("timing"), dict) else {}
        if decision == "accept":
            if timing.get("verdict") not in {None, "timing_ok"}:
                raise TripError(409, "PROPOSAL_CLOSED")  # 冲突或未核实的提案不可确认
            evidence_expires = timing.get("evidence_expires_at")
            if evidence_expires:
                try:
                    expires_dt = datetime.fromisoformat(str(evidence_expires))
                except ValueError:
                    expires_dt = None
                if expires_dt is not None:
                    if expires_dt.tzinfo is None:
                        expires_dt = expires_dt.replace(tzinfo=timezone.utc)
                    if now > expires_dt:
                        raise TripError(409, "EVIDENCE_EXPIRED")  # 路程证据过期，需重新预览
        candidate = payload["candidate"]  # 待提交计划
        paid = _paid_map(conn, runtime.environment, proposal["trip_id"])  # 提交前再读实付
        money = summarize_plan(candidate, paid)  # 重新计价
        new_rev = current_rev + 1  # 只加一版
        conn.execute(
            text(
                """
                INSERT INTO app.plan_versions (
                  environment, trip_id, revision, owner_id, status, known_fen, unknown_slots, remaining_fen, payload
                )
                -- 确认后写入新版本
                VALUES (
                  :environment, :trip_id, :revision, :owner_id, 'confirmed', :known_fen, CAST(:unknown AS jsonb), :remaining, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "environment": runtime.environment,
                "trip_id": proposal["trip_id"],
                "revision": new_rev,
                "owner_id": owner_id,
                "known_fen": money["known_fen"],
                "unknown": json.dumps(money["unknown_slots"]),
                "remaining": money["remaining_fen"],
                "payload": json.dumps(candidate, ensure_ascii=False),
            },
        )
        conn.execute(
            text("UPDATE app.trips SET revision = :revision WHERE id = :id"),
            {"revision": new_rev, "id": proposal["trip_id"]},
        )  # 旅行版本同步
        conn.execute(
            text("UPDATE app.plan_proposals SET status = 'accepted', decided_at = :moment WHERE id = :id"),
            {"moment": now, "id": proposal_id},
        )  # 提案关闭
        conn.execute(
            text(
                """
                INSERT INTO app.outbox (environment, id, owner_id, topic, payload)
                VALUES (:environment, :id, :owner_id, 'plan.committed', CAST(:payload AS jsonb))
                """
            ),
            {
                "environment": runtime.environment,
                "id": uuid.uuid4(),
                "owner_id": owner_id,
                "payload": json.dumps({"trip_id": str(proposal["trip_id"]), "revision": new_rev}),
            },
        )  # 事件经 outbox 发出
        conn.execute(
            text(
                """
                INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                VALUES (:environment, :id, :owner_id, :scope, :key, :request_hash, :result_ref)
                """
            ),
            {
                "environment": runtime.environment,
                "id": uuid.uuid4(),
                "owner_id": owner_id,
                "scope": DECIDE_SCOPE,
                "key": key,
                "request_hash": digest,
                "result_ref": proposal_id,
            },
        )  # 确认可重放
        return {
            "status": "ok",
            "decision": "accept",
            "trip_id": str(proposal["trip_id"]),
            "revision": new_rev,
            "known_fen": money["known_fen"],
            "unknown_slots": money["unknown_slots"],
            "remaining_fen": money["remaining_fen"],
        }  # 新版本结果


def add_event(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, key: str, body: dict) -> dict:
    """作用：写入一条到访事实。确认计划不会自动写成到访。
    输入：runtime、owner_id、trip_id、幂等键、body。
    输出：含 event_id 的字典。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")  # 写事件要幂等
    place_id = str(body.get("place_id") or "").strip()  # 地点编号
    kind = str(body.get("kind") or "visited")  # 默认到访
    if not place_id:
        raise TripError(422, "INVALID_INPUT")  # 必须有地点
    digest = request_hash({"place_id": place_id, "kind": kind, "note": body.get("note") or ""})  # 指纹
    event_id = uuid.uuid4()  # 新事件
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 当前用户
        existing = conn.execute(
            text("SELECT result_ref, request_hash FROM app.idempotency WHERE scope = :scope AND key = :key"),
            {"scope": EVENT_SCOPE, "key": key},
        ).first()
        if existing is not None:
            if existing[1] != digest:
                raise TripError(409, "IDEMPOTENCY_MISMATCH")
            return {"event_id": str(existing[0])}  # 重放
        trip = conn.execute(text("SELECT id FROM app.trips WHERE id = :id"), {"id": trip_id}).first()
        if trip is None:
            raise TripError(404, "NOT_FOUND")
        moment = body.get("occurred_at") or datetime.now(timezone.utc).isoformat()  # 发生时间
        conn.execute(
            text(
                """
                INSERT INTO app.trip_events (environment, id, owner_id, trip_id, kind, place_id, note, occurred_at)
                VALUES (:environment, :id, :owner_id, :trip_id, :kind, :place_id, :note, CAST(:occurred_at AS timestamptz))
                """
            ),
            {
                "environment": runtime.environment,
                "id": event_id,
                "owner_id": owner_id,
                "trip_id": trip_id,
                "kind": kind,
                "place_id": place_id,
                "note": str(body.get("note") or ""),
                "occurred_at": moment,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                VALUES (:environment, :id, :owner_id, :scope, :key, :request_hash, :result_ref)
                """
            ),
            {
                "environment": runtime.environment,
                "id": uuid.uuid4(),
                "owner_id": owner_id,
                "scope": EVENT_SCOPE,
                "key": key,
                "request_hash": digest,
                "result_ref": event_id,
            },
        )
    return {"event_id": str(event_id)}  # 只回编号


def list_events(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID) -> list[dict]:
    """作用：列出这趟旅行的到访事件。
    输入：runtime、owner_id、trip_id。
    输出：事件列表。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只看自己的
        rows = conn.execute(
            text(
                """
                SELECT id, kind, place_id, note, occurred_at FROM app.trip_events
                -- 按发生时间排列
                WHERE trip_id = :trip_id
                ORDER BY occurred_at
                """
            ),
            {"trip_id": trip_id},
        ).mappings().all()
    return [
        {
            "event_id": str(row["id"]),
            "kind": row["kind"],
            "place_id": row["place_id"],
            "note": row["note"],
            "occurred_at": row["occurred_at"].isoformat(),
        }
        for row in rows
    ]  # 给读取接口


def add_expense(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, key: str, body: dict) -> dict:
    """作用：记录一笔实付或计划外消费。已付项在后续汇总中替代估价。
    输入：runtime、owner_id、trip_id、幂等键、body（slot 可空，title/category 为自由消费信息）。
    输出：含 expense_id 的字典。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")  # 写支出要幂等
    raw_slot = body.get("slot")  # 费用行，可为空表示计划外自由消费
    slot = raw_slot if isinstance(raw_slot, int) else None
    if raw_slot is not None and not isinstance(raw_slot, int):
        raise TripError(422, "INVALID_INPUT")
    amount = body.get("amount_fen")  # 实付分
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
        raise TripError(422, "INVALID_INPUT")  # 金额必须是整数分
    title = str(body.get("title") or "").strip()[:80]
    category = str(body.get("category") or "其他").strip()[:20] or "其他"
    if slot is None and not title:
        title = "一笔支出"
    refund_status = str(body.get("refund_status") or "none")
    digest = request_hash(
        {
            "slot": slot,
            "amount_fen": amount,
            "refund_status": refund_status,
            "title": title,
            "category": category,
        }
    )  # 指纹
    expense_id = uuid.uuid4()  # 新支出
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 当前用户
        existing = conn.execute(
            text("SELECT result_ref, request_hash FROM app.idempotency WHERE scope = :scope AND key = :key"),
            {"scope": EXPENSE_SCOPE, "key": key},
        ).first()
        if existing is not None:
            if existing[1] != digest:
                raise TripError(409, "IDEMPOTENCY_MISMATCH")
            saved = conn.execute(
                text("SELECT amount_fen, source, slot, title, category FROM app.trip_expenses WHERE id = :id"),
                {"id": existing[0]},
            ).mappings().first()
            return {
                "expense_id": str(existing[0]),
                "source": saved["source"] if saved else "user",
                "amount_fen": saved["amount_fen"] if saved else amount,
                "slot": saved["slot"] if saved else slot,
                "title": saved["title"] if saved else title,
                "category": saved["category"] if saved else category,
                "kept": True,
            }  # 重放
        trip = conn.execute(text("SELECT id FROM app.trips WHERE id = :id"), {"id": trip_id}).first()
        if trip is None:
            raise TripError(404, "NOT_FOUND")
        if slot is not None:
            paid = conn.execute(
                text(
                    """
                    SELECT id, amount_fen, source, title, category FROM app.trip_expenses
                    WHERE trip_id = :trip_id AND slot = :slot AND refund_status <> 'refunded'
                    ORDER BY created_at
                    LIMIT 1
                    """
                ),
                {"trip_id": trip_id, "slot": slot},
            ).mappings().first()
            if paid is not None:
                conn.execute(
                    text(
                        """
                        INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                        VALUES (:environment, :id, :owner_id, :scope, :key, :request_hash, :result_ref)
                        """
                    ),
                    {
                        "environment": runtime.environment,
                        "id": uuid.uuid4(),
                        "owner_id": owner_id,
                        "scope": EXPENSE_SCOPE,
                        "key": key,
                        "request_hash": digest,
                        "result_ref": paid["id"],
                    },
                )
                return {
                    "expense_id": str(paid["id"]),
                    "source": paid["source"],
                    "amount_fen": paid["amount_fen"],
                    "slot": slot,
                    "title": paid["title"] or title,
                    "category": paid["category"] or category,
                    "kept": True,
                }  # 已付项不被后续报价覆盖或累加
        conn.execute(
            text(
                """
                INSERT INTO app.trip_expenses (
                  environment, id, owner_id, trip_id, slot, amount_fen, source, refund_status, title, category
                )
                VALUES (
                  :environment, :id, :owner_id, :trip_id, :slot, :amount_fen, :source, :refund_status, :title, :category
                )
                """
            ),
            {
                "environment": runtime.environment,
                "id": expense_id,
                "owner_id": owner_id,
                "trip_id": trip_id,
                "slot": slot,
                "amount_fen": amount,
                "source": str(body.get("source") or "user"),
                "refund_status": refund_status,
                "title": title,
                "category": category,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                VALUES (:environment, :id, :owner_id, :scope, :key, :request_hash, :result_ref)
                """
            ),
            {
                "environment": runtime.environment,
                "id": uuid.uuid4(),
                "owner_id": owner_id,
                "scope": EXPENSE_SCOPE,
                "key": key,
                "request_hash": digest,
                "result_ref": expense_id,
            },
        )
    return {
        "expense_id": str(expense_id),
        "source": str(body.get("source") or "user"),
        "amount_fen": amount,
        "slot": slot,
        "title": title,
        "category": category,
        "kept": False,
    }  # 手填来源对外可见
