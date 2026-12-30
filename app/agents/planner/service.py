"""Planner 只生成提案，不直接改正式版本。"""
import copy  # 复制当前计划再改候选
import hashlib  # 预览摘要
import json  # 规范化差异
import uuid  # 提案编号
from datetime import datetime, timedelta, timezone  # 提案有效期

from sqlalchemy import text  # 写入提案

from app.agents.planner.itinerary_check import apply_goal_to_plan  # 共享时间/路程检查与局部重排
from app.agents.planner.sample import qinghe_plan  # 验收样例
from app.agents.planner.validator import summarize_plan, validate_plan  # 费用和硬约束
from app.services.plan_time import overlaps_locked, shift_activity, sort_activities
from app.services.plans import _paid_map, read_plan  # 读当前正式版本和实付
from app.services.trips import TripError, bind_user, request_hash  # 错误和幂等

PROPOSE_SCOPE = "proposal.create"  # 生成提案的幂等范围
TTL_MIN = 15  # 与配置 proposal_ttl_min 一致


def _now(runtime) -> datetime:
    """作用：取当前时刻。
    输入：runtime 可带测试时钟。
    输出：带时区的时刻。
    """
    clock = getattr(runtime, "clock", None)  # 测试时钟
    if clock is not None:
        moment = clock()  # 冻结时刻
        if moment.tzinfo is None:
            return moment.replace(tzinfo=timezone.utc)  # 补时区
        return moment  # 已有时区
    return datetime.now(timezone.utc)  # 正式运行用 UTC


def _preview_ref(proposal_id: uuid.UUID, candidate: dict) -> str:
    """作用：把提案和候选计划收成预览摘要。
    输入：proposal_id 和 candidate。
    输出：preview_ 前缀的短摘要。
    """
    raw = json.dumps({"id": str(proposal_id), "candidate": candidate}, ensure_ascii=False, sort_keys=True)  # 稳定序列化
    return "preview_" + hashlib.sha256(raw.encode()).hexdigest()[:12]  # 确认时必须带回


def _apply_goal(plan: dict, goal: dict) -> dict:
    """作用：按目标生成候选计划，不改已到访和锁定项。
    输入：plan 为当前计划；goal 为变更目标。
    输出：候选计划。
    """
    candidate = copy.deepcopy(plan)  # 不改原对象
    remove_ids = set(goal.get("remove_activity_ids") or [])  # 要取消的活动
    kept = []  # 保留的活动
    removed_slots = set()  # 跟着取消的费用行
    for item in candidate.get("activities") or []:
        if item["id"] in remove_ids:
            if item.get("status") == "visited" or item.get("locked") or item.get("reservation"):
                kept.append(item)  # 固定项删不掉，留给校验器拒绝
                continue
            if item.get("cost_slot") is not None:
                removed_slots.add(int(item["cost_slot"]))  # 未付款活动的估价一并拿掉
            continue
        kept.append(item)  # 未点名的活动保留
    candidate["activities"] = kept  # 写回活动
    if goal.get("keep_paid_costs"):
        removed_slots = set()  # 已付款时不能直接扣掉费用行
    candidate["costs"] = [row for row in candidate.get("costs") or [] if int(row["slot"]) not in removed_slots]  # 去掉未付门票
    if goal.get("clear_cost_slots"):
        blank = set(int(slot) for slot in goal["clear_cost_slots"])  # 要改成未知的费用行
        for row in candidate["costs"]:
            if int(row["slot"]) in blank:
                row["unit_fen"] = None  # 缺价保持空，不写成 0
    for extra in goal.get("add_activities") or []:
        candidate["activities"].append(extra)  # 追加候选活动
    move = goal.get("reschedule") or {}
    if isinstance(move, dict) and move.get("activity_id") and move.get("start"):
        for item in candidate.get("activities") or []:
            if item["id"] == move["activity_id"] and not item.get("locked") and item.get("status") != "visited":
                shift_activity(item, str(move["start"]))  # 保留原时长，点事件两端一起改
        if overlaps_locked(candidate, str(move["activity_id"])):
            candidate["conflict"] = "LOCKED_OVERLAP"
    candidate["activities"] = sort_activities(candidate.get("activities") or [])
    if goal.get("extra_cost_fen"):
        candidate["approved_extra_fen"] = int(candidate.get("approved_extra_fen") or 0)  # 未确认前不自动同意加价
    return candidate  # 交给校验器


def _proposal_scope(trip_id: uuid.UUID) -> str:
    """生成提案的幂等范围限定到当前账号的旅行。"""
    return f"{PROPOSE_SCOPE}:{trip_id}"


def _apply_cost_goal(plan: dict, source_plan: dict, goal: dict) -> dict:
    """作用：把取消活动、清空估价和额外消费等费用目标应用到候选计划。
    输入：plan 为候选计划；source_plan 为当前正式计划；goal 为变更目标。
    输出：调整后的候选计划。
    """
    candidate = copy.deepcopy(plan)
    remove_ids = set(str(item) for item in (goal.get("remove_activity_ids") or []))
    if not goal.get("keep_paid_costs"):
        removed_slots = set()
        for item in source_plan.get("activities") or []:
            if str(item.get("id") or "") in remove_ids and item.get("cost_slot") is not None:
                removed_slots.add(int(item["cost_slot"]))
        candidate["costs"] = [
            row for row in candidate.get("costs") or [] if int(row.get("slot", -1)) not in removed_slots
        ]
    if goal.get("clear_cost_slots"):
        blank = set(int(slot) for slot in goal["clear_cost_slots"])
        for row in candidate.get("costs") or []:
            if int(row["slot"]) in blank:
                row["unit_fen"] = None
    if goal.get("extra_cost_fen"):
        candidate["approved_extra_fen"] = int(candidate.get("approved_extra_fen") or 0)
    return candidate


def create_proposal(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, key: str, body: dict, *, evidence_cache: dict | None = None) -> dict:
    """作用：根据当前版本生成一份待确认提案。
    输入：runtime、owner_id、trip_id、幂等键、body 含 base_revision 和 goal。
    输出：差异、费用和 preview_ref。冲突时不生成可提交提案。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")  # 生成提案要幂等
    raw_base = body.get("base_revision")
    if type(raw_base) is not int or raw_base < 0:
        raise TripError(422, "INVALID_INPUT")  # 基础版本必须是严格的非负整数
    base_revision = raw_base
    current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)  # 当前正式计划
    if current is None:
        raise TripError(404, "NOT_FOUND")  # 还没有计划
    if base_revision != current["revision"]:
        raise TripError(409, "VERSION_CONFLICT")  # 旧版本不能出新提案
    goal = body.get("goal") or {}  # 变更目标
    digest = request_hash({"base_revision": base_revision, "goal": goal})  # 指纹
    scope = _proposal_scope(trip_id)  # 同一编号在不同旅行互不复用
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 当前用户
        existing = conn.execute(
            text("SELECT result_ref, request_hash FROM app.idempotency WHERE scope = :scope AND key = :key"),
            {"scope": scope, "key": key},
        ).first()
        if existing is not None:
            if existing[1] != digest:
                raise TripError(409, "IDEMPOTENCY_MISMATCH")
            return read_proposal(runtime, owner_id, existing[0])  # 重放同一提案
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 读实付前先绑定用户
        paid = _paid_map(conn, runtime.environment, trip_id)  # 已付门票不能直接扣除
    if 4 in paid and paid[4].get("refund_status") != "refunded":
        goal = dict(goal)  # 复制后再改，避免改到请求原文
        goal["keep_paid_costs"] = True  # 退款未知时保留已付项
    timing = apply_goal_to_plan(
        runtime,
        owner_id,
        trip_id,
        current["plan"],
        goal,
        leg_cache=evidence_cache,
        evidence_key=key,
    )  # 共享检查/局部重排，事务外取路程证据
    if timing.get("verdict") == "needs_input" or (timing.get("conflicts") and not timing.get("changes")):
        candidate = copy.deepcopy(current["plan"])  # 输入不完整或固定项被拒绝时不改任何字段
    else:
        candidate = _apply_cost_goal(timing.get("candidate") or current["plan"], current["plan"], goal)  # 费用与取消联动
    if timing.get("verdict") == "blocked" and not timing.get("changes"):
        candidate.pop("conflict", None)
    evidence = {
        "return_travel_s": goal.get("return_travel_s"),
        "last_activity_s": goal.get("last_activity_s"),
        "remaining_to_return_s": goal.get("remaining_to_return_s"),
        "extra_cost_fen": goal.get("extra_cost_fen") or 0,
        "buffer_s": int(goal["buffer_s"]) if goal.get("buffer_s") is not None else 900,
    }  # 校验证据
    verdict = validate_plan(current["plan"], candidate, paid, evidence)  # 硬约束
    timing_reasons = [str(item.get("code")) for item in (timing.get("conflicts") or []) if item.get("code")]
    timing_reasons.extend(str(item.get("code")) for item in (timing.get("input_errors") or []) if item.get("code"))
    reasons = list(dict.fromkeys([*timing_reasons, *(verdict.get("reasons") or [])]))
    timing_verdict = str(timing.get("verdict") or "timing_ok")
    if timing_verdict == "needs_input":
        combined_status = "incomplete"
    elif timing_verdict == "blocked" or verdict["status"] == "conflict":
        combined_status = "conflict"
    elif timing_verdict == "unverified" or verdict["status"] == "incomplete":
        combined_status = "incomplete"
    else:
        combined_status = "feasible"
    before = summarize_plan(current["plan"], paid)  # 变更前
    proposal_id = uuid.uuid4()  # 新提案
    preview = _preview_ref(proposal_id, candidate)  # 预览摘要
    status = "needs_confirmation" if combined_status == "feasible" else combined_status  # 冲突或待核不能确认
    timing_payload = {
        "verdict": timing_verdict,
        "policy": timing.get("policy") or "strict",
        "conflicts": timing.get("conflicts") or [],
        "unverified_edges": timing.get("unverified_edges") or [],
        "evidence": timing.get("evidence") or [],
        "evidence_expires_at": timing.get("evidence_expires_at") or "",
        "options": timing.get("options") or [],
        "affected": timing.get("affected") or [],
        "input_errors": timing.get("input_errors") or [],
        "legacy_mode": bool(timing.get("legacy_mode")),
        "lodging_stays": timing.get("lodging_stays") or [],
    }
    payload = {
        "goal": goal,
        "candidate": candidate,
        "diff": {
            "remove_activity_ids": goal.get("remove_activity_ids") or [],
            "add_activities": goal.get("add_activities") or [],
            "changes": timing.get("changes") or [],
            "affected": timing.get("affected") or [],
        },
        "reasons": reasons,
        "timing": timing_payload,
        "before_fen": before["known_fen"],
        "after_fen": verdict["money"]["known_fen"],
    }  # 提案正文
    expires = _now(runtime) + timedelta(minutes=TTL_MIN)  # 15 分钟失效
    replay_ref = None
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 当前用户
        # 锁住旅行行，和确认提交时的版本更新串行；锁内重查当前正式版本。
        trip = conn.execute(
            text("SELECT id, revision FROM app.trips WHERE id = :id FOR UPDATE"),
            {"id": trip_id},
        ).first()
        if trip is None:
            raise TripError(404, "NOT_FOUND")
        latest = conn.execute(
            text(
                """
                SELECT revision FROM app.plan_versions
                WHERE environment = :environment AND trip_id = :trip_id
                ORDER BY revision DESC LIMIT 1
                """
            ),
            {"environment": runtime.environment, "trip_id": trip_id},
        ).first()
        if latest is None or int(latest[0]) != base_revision:
            raise TripError(409, "VERSION_CONFLICT")  # 读后到写入前换版，不能生成旧版本提案
        existing = conn.execute(
            text("SELECT result_ref, request_hash FROM app.idempotency WHERE scope = :scope AND key = :key"),
            {"scope": scope, "key": key},
        ).first()
        if existing is not None:
            if existing[1] != digest:
                raise TripError(409, "IDEMPOTENCY_MISMATCH")
            replay_ref = existing[0]
        else:
            conn.execute(
                text(
                    """
                    INSERT INTO app.plan_proposals (
                      environment, id, owner_id, trip_id, base_revision, status, preview_ref,
                      before_fen, after_fen, remaining_fen, payload, expires_at
                    )
                    -- 只保存提案，不改正式版本
                    VALUES (
                      :environment, :id, :owner_id, :trip_id, :base_revision, :status, :preview_ref,
                      :before_fen, :after_fen, :remaining_fen, CAST(:payload AS jsonb), :expires_at
                    )
                    """
                ),
                {
                    "environment": runtime.environment,
                    "id": proposal_id,
                    "owner_id": owner_id,
                    "trip_id": trip_id,
                    "base_revision": base_revision,
                    "status": status,
                    "preview_ref": preview,
                    "before_fen": before["known_fen"],
                    "after_fen": verdict["money"]["known_fen"],
                    "remaining_fen": verdict["money"]["remaining_fen"],
                    "payload": json.dumps(payload, ensure_ascii=False),
                    "expires_at": expires,  # 提案失效时刻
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
                    "scope": scope,
                    "key": key,
                    "request_hash": digest,
                    "result_ref": proposal_id,
                },
            )
    if replay_ref is not None:
        return read_proposal(runtime, owner_id, replay_ref)  # 并发同键时复用已提交提案
    return read_proposal(runtime, owner_id, proposal_id)  # 返回可展示差异


def read_proposal(runtime, owner_id: uuid.UUID, proposal_id: uuid.UUID) -> dict:
    """作用：读取一份提案的可展示差异。
    输入：runtime、owner_id、proposal_id。
    输出：提案字典。看不见时抛出 404。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只看自己的
        row = conn.execute(
            text(
                """
                SELECT id, trip_id, base_revision, status, preview_ref, before_fen, after_fen, remaining_fen, payload
                FROM app.plan_proposals
                -- 当前账号的提案
                WHERE id = :id
                """
            ),
            {"id": proposal_id},
        ).mappings().first()
    if row is None:
        raise TripError(404, "NOT_FOUND")  # 别人的提案当作不存在
    payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])  # 还原正文
    return {
        "proposal_id": str(row["id"]),
        "trip_id": str(row["trip_id"]),
        "status": row["status"],
        "base_revision": int(row["base_revision"]),
        "preview_ref": row["preview_ref"],
        "facts": {"before_fen": int(row["before_fen"]), "after_fen": row["after_fen"], "currency": "CNY"},
        "remaining_fen": row["remaining_fen"],
        "reasons": payload.get("reasons") or [],
        "diff": payload.get("diff") or {},
        "timing": payload.get("timing") or {},
        "actions": ["accept_proposal", "reject_proposal"] if row["status"] == "needs_confirmation" else [],
    }  # 不含他人计划全文以外的秘密；候选只在服务端保存


def sample_plan() -> dict:
    """作用：返回青禾市样例计划。
    输入：无。
    输出：计划字典。
    """
    return qinghe_plan()  # 测试和初始写入共用
