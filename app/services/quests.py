"""奇遇展示、状态流转、素材授权和成就。候选展示后才入库。"""
import json  # 分项和路线按 JSON 存
import re  # 从撤回原话里取可匹配词
import uuid  # 任务和素材编号
from datetime import datetime, timedelta  # 冷却和业务日
from pathlib import Path  # 隔离测试故障钩子只读本地旗标
from zoneinfo import ZoneInfo  # 与对话同一时区

from sqlalchemy import text  # 手写 SQL，便于和行级安全放在一起
from sqlalchemy.exc import IntegrityError  # 成就唯一约束

from app.agents.companion.skills.explorer.blind import feasible, hidden_route, revealed_route  # 盲盒不写计划
from app.agents.companion.skills.explorer.catalog import by_id  # 补齐话术
from app.agents.companion.skills.explorer.suggest import suggest  # 只读评分
from app.agents.companion.reminders import in_quiet  # 主动路径再次核对静默
from app.services.trips import TripError, bind_user, list_trips, request_hash  # 登录、幂等和错误

ZONE = ZoneInfo("Asia/Shanghai")  # 每日额度按上海日期
SUGGEST_SCOPE = "quest.suggest"  # 展示幂等
ACTION_SCOPE = "quest.action"  # 动作幂等
MATERIAL_SCOPE = "quest.material"  # 入账幂等
CLOSE_SCOPE = "trip.close"  # 结束旅行幂等
ACTIVE = {"taken", "doing", "review"}  # 进行中
BADGES = {
    "first_departure": ("初次启程", 1),
    "street_observer": ("街角观察员", 5),
    "sunset_collector": ("日落收藏家", 3),
    "journal": ("纸上旅行家", 1),
    "coffee": ("第一口香气", 1),
    "compass": ("城市漫游者", 3),
    "train": ("坐上慢车", 2),
    "bridge": ("桥上的风", 2),
    "moon": ("夜色收集者", 2),
    "dumpling": ("小笼侦探", 1),
    "market": ("人间烟火", 2),
    "blossom": ("花期来信", 2),
}  # 需求 §4.3 首版成就，其余为 V4 目录

BADGE_CATALOG = (
    {"id": "depart", "rule_id": "first_departure", "title": "初次启程", "rule": "确认结束一次旅行", "goal": 1, "group": "journey", "group_name": "旅途足迹", "icon": "/badges/depart.png"},
    {"id": "compass", "rule_id": "compass", "title": "城市漫游者", "rule": "在三个不同城市确认到访", "goal": 3, "group": "journey", "group_name": "旅途足迹", "icon": "/badges/compass.png"},
    {"id": "train", "rule_id": "train", "title": "坐上慢车", "rule": "记录两次实际乘车的经历", "goal": 2, "group": "journey", "group_name": "旅途足迹", "icon": "/badges/train.png"},
    {"id": "camera", "rule_id": "street_observer", "title": "街角观察员", "rule": "完成五个不同的街景观察任务", "goal": 5, "group": "street", "group_name": "城市观察", "icon": "/badges/camera.png"},
    {"id": "bridge", "rule_id": "bridge", "title": "桥上的风", "rule": "完成两项不同的桥梁观察任务", "goal": 2, "group": "street", "group_name": "城市观察", "icon": "/badges/bridge.png"},
    {"id": "moon", "rule_id": "moon", "title": "夜色收集者", "rule": "在两个不同夜晚完成夜景奇遇", "goal": 2, "group": "street", "group_name": "城市观察", "icon": "/badges/moon.png"},
    {"id": "coffee", "rule_id": "coffee", "title": "第一口香气", "rule": "完成一次饮品短评奇遇", "goal": 1, "group": "taste", "group_name": "在地风味", "icon": "/badges/coffee.png"},
    {"id": "dumpling", "rule_id": "dumpling", "title": "小笼侦探", "rule": "完成一次当地小吃观察奇遇", "goal": 1, "group": "taste", "group_name": "在地风味", "icon": "/badges/dumpling.png"},
    {"id": "market", "rule_id": "market", "title": "人间烟火", "rule": "在两处不同的市集完成观察任务", "goal": 2, "group": "taste", "group_name": "在地风味", "icon": "/badges/market.png"},
    {"id": "sunset", "rule_id": "sunset_collector", "title": "日落收藏家", "rule": "在三个不同的已确认地点记录日落", "goal": 3, "group": "moment", "group_name": "时光收藏", "icon": "/badges/sunset.png"},
    {"id": "blossom", "rule_id": "blossom", "title": "花期来信", "rule": "在两个不同地点完成花草观察", "goal": 2, "group": "moment", "group_name": "时光收藏", "icon": "/badges/blossom.png"},
    {"id": "journal", "rule_id": "journal", "title": "纸上旅行家", "rule": "保存第一本有内容的旅行手账", "goal": 1, "group": "moment", "group_name": "时光收藏", "icon": "/badges/journal.png"},
)


def now_of(runtime) -> datetime:
    """作用：取当前时刻。测试可注入时钟。
    输入：runtime 可选带 clock。
    输出：带上海时区的时刻。
    """
    clock = getattr(runtime, "clock", None)  # 正式运行没有
    if clock is not None:
        return clock()  # 冻结时刻
    return datetime.now(ZONE)  # 上海当前时间


def present_quest(runtime, owner_id: uuid.UUID, key: str, body: dict) -> dict:
    """作用：调用 Skill 并把真正展示的那一条写成已推荐。
    输入：runtime、owner_id、幂等键、body 含模式、触发和情境。
    输出：建议或空结果。主动路径未授权时不入库。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")  # 展示也要能重放
    digest = request_hash(body)  # 同键同文
    replay = _replay(runtime, owner_id, SUGGEST_SCOPE, key, digest)  # 已展示则读回
    if replay is not None:
        return replay  # 不再评分
    trigger = str(body.get("trigger") or "user_request")  # 默认用户点选
    context = dict(body.get("context") or {})  # 现场条件
    context["now"] = now_of(runtime)  # 冷却和静默
    if body.get("mode"):
        context["mode"] = body["mode"]  # 自然、轻或游戏
    history = load_history(runtime, owner_id, context["now"])  # 额度、跳过和完成
    if trigger != "user_request" and body.get("blind_box"):
        return _empty("NOT_USER_BLIND")  # 盲盒必须用户主动请求
    if body.get("blind_box"):
        return _present_blind(runtime, owner_id, key, digest, body, context, history, trigger)  # 先核路线
    result = suggest(context, body.get("preferences") or {}, None, history, trigger)  # 只读
    if result["status"] != "suggested":
        return {
            "status": "empty",
            "quest": None,
            "filtered": result.get("filtered") or [],
            "scores": None,
            "plan_writes": 0,
            "network": False,
        }  # 空结果不入库，也不算新奇遇
    item = result["item"]  # 结构化建议
    quest_id = uuid.uuid4()  # 展示后才有编号
    payload = {
        "prompt": item["prompt"],
        "alternative": item["alternative"],
        "allowed_actions": item["allowed_actions"],
        "photo": item.get("photo"),
        "output_type": item.get("output_type"),
        "layer": item.get("layer"),
        "source_ids": item.get("source_ids") or [],
        "mode": body.get("mode") or "natural",
    }  # 不含自动写入
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只能写自己
        _insert_quest(
            conn,
            runtime.environment,
            owner_id,
            quest_id,
            body.get("trip_id"),
            item,
            trigger,
            result["scores"],
            payload,
            context["now"],
        )  # 状态 offered
        _save_idempotency(conn, runtime.environment, owner_id, SUGGEST_SCOPE, key, digest, quest_id)  # 重放读这一条
    view = read_quest(runtime, owner_id, quest_id)  # 对外形状
    view["scores"] = result["scores"]  # 分数解释
    view["filtered"] = result.get("filtered") or []
    view["plan_writes"] = 0
    view["network"] = False
    return view  # 已推荐


def apply_action(runtime, owner_id: uuid.UUID, quest_id: uuid.UUID, key: str, body: dict) -> dict:
    """作用：按用户动作推进任务状态。完成回执幂等。
    输入：runtime、owner_id、quest_id、幂等键、body.action。
    输出：任务当前状态和本次新发的成就。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")  # 写动作必须能重放
    digest = request_hash({"quest_id": str(quest_id), **body})  # 同一动作同一指纹
    replay = _replay(runtime, owner_id, ACTION_SCOPE, key, digest)  # 重放
    if replay is not None:
        return replay  # 不再发奖
    action = str(body.get("action") or "")  # accept、skip、confirm、complete、reveal、cancel、forget
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 行级安全
        row = conn.execute(
            text("SELECT * FROM app.quests WHERE id = :id"),
            {"id": quest_id},
        ).mappings().first()  # 自己的任务
        if row is None:
            raise TripError(404, "NOT_FOUND")  # 别人的当不存在
        state = row["state"]  # 当前状态
        payload = _json(row["payload"])  # 路线和话术
        awards = []  # 这次新插入的成就
        trip_for_forget = None  # 删除来源后要拿掉手账记忆
        if action == "reveal":
            if row["scope"] != "blind_box":
                raise TripError(422, "INVALID_INPUT")  # 只有盲盒能揭晓
            payload.update(revealed_route())  # 地点名与内部一致
            conn.execute(
                text("UPDATE app.quests SET payload = :payload WHERE id = :id"),
                {"payload": json.dumps(payload, ensure_ascii=False), "id": quest_id},
            )  # 不改正式计划
        elif action == "skip":
            state = _transit(state, "skipped")  # 已推荐 → 跳过
            conn.execute(
                text("UPDATE app.quests SET state = :state WHERE id = :id"),
                {"state": state, "id": quest_id},
            )
        elif action in {"cancel", "forget"}:
            if action == "forget" and state == "done":
                state = "cancelled"  # 删除来源后重算成就进度
            else:
                state = _transit(state, "cancelled")  # 进行中可取消
            conn.execute(
                text("UPDATE app.quests SET state = :state, completed_at = NULL WHERE id = :id"),
                {"state": state, "id": quest_id},
            )
            if action == "forget":
                conn.execute(
                    text("UPDATE app.quest_materials SET revoked_at = now(), allowed_for_journal = false WHERE quest_id = :id AND revoked_at IS NULL"),
                    {"id": quest_id},
                )
                trip_for_forget = row.get("trip_id")
        elif action == "accept":
            state = _transit(state, "taken")  # 已推荐 → 已接受
            conn.execute(
                text("UPDATE app.quests SET state = :state WHERE id = :id"),
                {"state": state, "id": quest_id},
            )
        elif action in {"confirm", "complete"}:
            if action == "complete" and str(__import__("os").environ.get("TM_QA_GRANT_HOOK") or "") == "1":
                flag = Path("/tmp/tm-r6-complete-fail")
                if flag.exists():
                    flag.unlink()
                    raise TripError(503, "COMPLETE_FAILED")
            if state == "offered" and action == "complete":
                state = "taken"  # 手动完成允许一次走完
            if state == "offered" and action == "confirm":
                raise TripError(422, "INVALID_STATE")  # 确认前要先接受
            if state == "taken":
                state = "doing"  # 接受后立即开始
            if state == "doing":
                state = "review"  # 提交待确认
            state = _transit(state, "done") if state != "done" else "done"  # 待确认 → 完成
            moment = now_of(runtime)  # 完成时刻
            conn.execute(
                text("UPDATE app.quests SET state = :state, completed_at = :done WHERE id = :id"),
                {"state": state, "done": moment, "id": quest_id},
            )
            awards = _grant_on_complete(conn, runtime.environment, owner_id, row, moment)  # 唯一约束防双发
        else:
            raise TripError(422, "INVALID_INPUT")  # 未知动作
        view = _quest_view(row, payload, state)  # 当前对外形状
        view["awards"] = awards  # 这次新徽章
        view["plan_writes"] = 0
        view["network"] = False
        _save_idempotency(conn, runtime.environment, owner_id, ACTION_SCOPE, key, digest, quest_id)  # 同键读回
        conn.execute(
            text("UPDATE app.idempotency SET result_ref = :ref WHERE scope = :scope AND key = :key"),
            {"ref": quest_id, "scope": ACTION_SCOPE, "key": key},
        )  # 结果仍指向任务
    if action == "forget" and trip_for_forget:
        from app.journal.moments import omit_source

        omit_source(runtime, owner_id, trip_for_forget, str(quest_id))
    saved = read_quest(runtime, owner_id, quest_id)  # 提交后再读，避免未提交内容
    saved["awards"] = awards
    saved["plan_writes"] = 0
    saved["network"] = False
    return saved  # 给接口


def save_material(runtime, owner_id: uuid.UUID, quest_id: uuid.UUID, key: str, body: dict) -> dict:
    """作用：用户主动加入手账后才创建已授权素材。只聊聊不入库。
    输入：runtime、owner_id、quest_id、幂等键、body。
    输出：素材列表。join_journal 为假时为空。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")  # 入账要能重放
    digest = request_hash({"quest_id": str(quest_id), **body})  # 指纹
    replay = _replay(runtime, owner_id, MATERIAL_SCOPE, key, digest)  # 重放
    if replay is not None:
        return replay
    note = str(body.get("text") or "").strip()
    keep_note = bool(body.get("keep_note"))
    if not body.get("join_journal"):
        if not keep_note or not note:
            empty = {"items": [], "joined": False}  # 没有原话就不代填标题
            _store_json_idempotency(runtime, owner_id, MATERIAL_SCOPE, key, digest, empty)  # 重放仍为空
            return empty
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            quest = conn.execute(text("SELECT id, state FROM app.quests WHERE id = :id"), {"id": quest_id}).first()
            if quest is None:
                raise TripError(404, "NOT_FOUND")
            material_id = _reuse_or_insert_material(
                conn,
                runtime.environment,
                owner_id,
                quest_id,
                str(body.get("kind") or "note"),
                note,
                body.get("rating"),
                False,
                preserve_allowed=True,
            )
            _save_idempotency(conn, runtime.environment, owner_id, MATERIAL_SCOPE, key, digest, material_id)
        items = list_materials(runtime, owner_id, quest_id)
        saved = {"items": items, "joined": False, "kept": True}
        return saved
    if str(__import__("os").environ.get("TM_QA_GRANT_HOOK") or "") == "1":
        flag = Path("/tmp/tm-r5-grant-fail")
        if flag.exists():
            flag.unlink()
            from app.qa_events import emit

            emit("abort", source=str(quest_id), commit_ref="grant-failed")
            raise TripError(503, "GRANT_FAILED")
    if not note:
        raise TripError(422, "NEED_NOTE")  # 加入手账必须有原话，不能拿标题代填
    kind = str(body.get("kind") or "note")  # 短评、评分或观察
    rating = body.get("rating")  # 可空
    if rating is not None:
        rating = int(rating)  # 1–10
        if rating < 1 or rating > 10:
            raise TripError(422, "INVALID_INPUT")  # 评分越界
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        quest = conn.execute(text("SELECT id, state, trip_id FROM app.quests WHERE id = :id"), {"id": quest_id}).first()
        if quest is None:
            raise TripError(404, "NOT_FOUND")  # 看不见别人的任务
        if str(quest[1] or "") != "done":
            raise TripError(409, "QUEST_NOT_DONE")  # 未完成任务不能授权入手账
        material_id = _reuse_or_insert_material(conn, runtime.environment, owner_id, quest_id, kind, note, rating, True)
        _save_idempotency(conn, runtime.environment, owner_id, MATERIAL_SCOPE, key, digest, material_id)
        trip_row = conn.execute(text("SELECT trip_id FROM app.quests WHERE id = :id"), {"id": quest_id}).first()
        trip_id = trip_row[0] if trip_row else None
    if trip_id and note:
        from app.journal.moments import restore_quest_moment

        restored = restore_quest_moment(runtime, owner_id, trip_id, note, quest_id)
        from app.journal.book import cite_source_in_book

        cite_source_in_book(runtime, owner_id, trip_id, str(quest_id), note)
    else:
        restored = {}
    items = list_materials(runtime, owner_id, quest_id)  # 当前任务的素材
    moment = ((restored or {}).get("items") or [{}])[0]
    from app.qa_events import emit

    emit(
        "grant",
        source=str(quest_id),
        version=str(moment.get("version") or 1),
        commit_ref=str(moment.get("id") or quest_id),
        moment=str(moment.get("id") or ""),
    )
    return {"items": items, "joined": True}


def revoke_material(runtime, owner_id: uuid.UUID, quest_id: uuid.UUID, key: str) -> dict:
    """作用：移出手账，保留完成记录和成就进度。
    输入：runtime、owner_id、quest_id、幂等键。
    输出：joined 为假，任务仍是完成。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")
    digest = request_hash({"quest_id": str(quest_id), "action": "revoke"})
    replay = _replay(runtime, owner_id, MATERIAL_SCOPE, key, digest)
    if replay is not None:
        return replay
    saved = withdraw_journal_auth(runtime, owner_id, quest_id)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        _save_idempotency(conn, runtime.environment, owner_id, MATERIAL_SCOPE, key, digest, quest_id)
    return saved


def withdraw_journal_auth(runtime, owner_id: uuid.UUID, quest_id: uuid.UUID) -> dict:
    """作用：聊天移出和记录页移出共用。只关掉手账授权，小记和完成状态留下。
    输入：runtime、owner_id、quest_id。
    输出：joined 为假，revoked_at 不变。
    """
    from app.journal.moments import omit_source_conn

    trip_id = None
    already = False
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        quest = conn.execute(text("SELECT id, trip_id, state FROM app.quests WHERE id = :id"), {"id": quest_id}).mappings().first()
        if quest is None:
            raise TripError(404, "NOT_FOUND")
        trip_id = quest["trip_id"]
        current = conn.execute(
            text(
                """
                SELECT allowed_for_journal FROM app.quest_materials
                WHERE quest_id = :id AND revoked_at IS NULL
                ORDER BY created_at DESC LIMIT 1
                """
            ),
            {"id": quest_id},
        ).first()
        already = current is not None and not bool(current[0])
        conn.execute(
            text("UPDATE app.quest_materials SET allowed_for_journal = false WHERE quest_id = :id AND revoked_at IS NULL"),
            {"id": quest_id},
        )
        if trip_id:
            omit_source_conn(conn, runtime, owner_id, trip_id, str(quest_id), now_of(runtime))
    if trip_id:
        from app.journal.book import drop_journal_refs

        drop_journal_refs(runtime, owner_id, trip_id, str(quest_id))
    from app.qa_events import emit

    emit("revoke", source=str(quest_id), commit_ref=str(quest_id))
    saved = {
        "items": list_materials(runtime, owner_id, quest_id),
        "joined": False,
        "state": read_quest(runtime, owner_id, quest_id)["state"],
        "already": already,
        "quest_id": str(quest_id),
    }
    return saved


def omit_journal_by_needle(runtime, owner_id: uuid.UUID, trip_id, needle: str) -> dict | None:
    """作用：按小记原话定位奇遇来源，再走统一移出。
    输入：runtime、owner_id、trip_id、针。
    输出：移出结果；没有对应奇遇素材时为空。
    """
    return resolve_omit_target(runtime, owner_id, trip_id, needle)


def resolve_omit_target(runtime, owner_id: uuid.UUID, trip_id, spoken: str) -> dict | None:
    """作用：在当前已授权素材里按原话词项或唯一指代定位要撤回的来源。
    输入：runtime、owner_id、trip_id、用户原话。
    输出：移出结果；对不上或需要追问时带原因。
    """
    text_spoken = str(spoken or "").strip()
    if not text_spoken:
        return None
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                """
                SELECT q.id, m.body
                FROM app.quests q
                JOIN app.quest_materials m ON m.quest_id = q.id
                WHERE q.trip_id = :trip AND q.state <> 'cancelled' AND m.revoked_at IS NULL
                ORDER BY m.created_at DESC
                """
            ),
            {"trip": trip_id},
        ).all()
    materials = []
    seen = set()
    for quest_id, body in rows:
        if quest_id in seen:
            continue
        seen.add(quest_id)
        materials.append((quest_id, str(body or "")))
    if not materials:
        return None
    # 「别动 / 不要动」后面的对象是保留项，不能拿来定位要移出的来源。
    from app.journal.match import ngrams, score_blob, unique_best

    spoken_for_match = re.split(r"(?:别动|不要动|别改|不要改|不要碰|先别动)", text_spoken, maxsplit=1)[0]
    tokens = ngrams(spoken_for_match)
    scored = [(score_blob(tokens, body), quest_id) for quest_id, body in materials]
    hit = unique_best(scored)
    if hit is not None:
        return withdraw_journal_auth(runtime, owner_id, hit)
    if any(score > 0 for score, _ in scored):
        return {"ambiguous": True, "items": []}
    if tokens and not re.search(r"(刚才那条|那次奇遇|刚才那次|这条奇遇)", text_spoken):
        return {"missing": True, "items": []}
    if len(materials) == 1 and re.search(r"(刚才|那条|那次|这条)", text_spoken):
        return withdraw_journal_auth(runtime, owner_id, materials[0][0])
    if not tokens and len(materials) == 1:
        return withdraw_journal_auth(runtime, owner_id, materials[0][0])
    return None


def _reuse_or_insert_material(conn, environment, owner_id, quest_id, kind, note, rating, allowed: bool, preserve_allowed: bool = False):
    """作用：同一任务只保留一条未删除素材。重新加入时改授权，不另插一行。
    输入：连接和素材字段。
    输出：素材编号。
    """
    existing = conn.execute(
        text(
            """
            SELECT id, allowed_for_journal FROM app.quest_materials
            WHERE quest_id = :quest_id AND revoked_at IS NULL
            ORDER BY created_at DESC LIMIT 1
            """
        ),
        {"quest_id": quest_id},
    ).mappings().first()
    if existing is not None:
        next_allowed = bool(existing["allowed_for_journal"]) if preserve_allowed else allowed
        conn.execute(
            text(
                """
                UPDATE app.quest_materials
                SET kind = :kind, body = :body, rating = :rating, allowed_for_journal = :allowed
                WHERE id = :id
                """
            ),
            {"kind": kind, "body": note, "rating": rating, "allowed": next_allowed, "id": existing["id"]},
        )
        return existing["id"]
    material_id = uuid.uuid4()
    conn.execute(
        text(
            """
            INSERT INTO app.quest_materials (
              environment, id, owner_id, quest_id, kind, body, rating, allowed_for_journal
            )
            VALUES (:environment, :id, :owner, :quest_id, :kind, :body, :rating, :allowed)
            """
        ),
        {
            "environment": environment,
            "id": material_id,
            "owner": owner_id,
            "quest_id": quest_id,
            "kind": kind,
            "body": note,
            "rating": rating,
            "allowed": allowed,
        },
    )
    return material_id


def forget_preview(runtime, owner_id: uuid.UUID, quest_id: uuid.UUID) -> dict:
    """作用：删除来源前展示受影响的手账和徽章。此时不写库。
    输入：runtime、owner_id、quest_id。
    输出：手账列表和徽章进度前后。
    """
    quest = read_quest(runtime, owner_id, quest_id)
    journals = []
    trip_id = None
    snapshot = {}
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(text("SELECT trip_id, scene, theme, template_id, state FROM app.quests WHERE id = :id"), {"id": quest_id}).mappings().first()
        if row is None:
            raise TripError(404, "NOT_FOUND")
        snapshot = dict(row)
        trip_id = row["trip_id"]
        if trip_id:
            for item in conn.execute(
                text("SELECT id, title FROM app.journals WHERE trip_id = :trip"),
                {"trip": trip_id},
            ).mappings().all():
                journals.append({"journal_id": str(item["id"]), "title": item["title"] or "手账"})
    progress = _badge_progress(runtime, owner_id)
    badges = []
    for rule in BADGE_CATALOG:
        count = int(progress.get(rule["rule_id"], 0))
        after = count
        if quest.get("state") == "done" and _quest_feeds_rule(snapshot, rule["rule_id"]):
            after = max(0, count - 1)
        if count != after or (count >= int(rule["goal"]) and after < int(rule["goal"])):
            badges.append(
                {
                    "id": rule["id"],
                    "title": rule["title"],
                    "before": f"{min(count, rule['goal'])}/{rule['goal']}",
                    "after": f"{min(after, rule['goal'])}/{rule['goal']}",
                }
            )
    return {"quest_id": str(quest_id), "prompt": quest.get("prompt") or "", "journals": journals, "badges": badges}


def list_badge_records(runtime, owner_id: uuid.UUID, badge_id: str) -> dict:
    """作用：按成就编号列出有贡献的旅行和事件。没有贡献的旅行不出现。
    输入：runtime、owner_id、badge_id 或 rule_id。
    输出：按旅行分组的记录。
    """
    rule = next((item for item in BADGE_CATALOG if item["id"] == badge_id or item["rule_id"] == badge_id), None)
    if rule is None:
        raise TripError(404, "NOT_FOUND")
    trips = {item["trip_id"]: item for item in list_trips(runtime.engine, owner_id, runtime.environment)}
    grouped: dict[str, list] = {}
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = _badge_source_rows(conn, rule["rule_id"])
    source_ids = {str(item.get("id") or "") for item in rows}
    trip_ids = []
    for item in rows:
        trip_id = str(item.get("trip_id") or "")
        if trip_id and trip_id not in trip_ids:
            trip_ids.append(trip_id)
    from app.journal.book import list_trip_records

    result = []
    for trip_id in trip_ids:
        projected = list_trip_records(runtime, owner_id, uuid.UUID(trip_id)).get("items") or []
        items = [item for item in projected if str(item.get("id") or "") in source_ids or item.get("kind") != "quest"]
        if rule["rule_id"] in {"street_observer", "coffee", "sunset_collector", "moon", "bridge", "dumpling", "market", "blossom", "compass"}:
            items = [item for item in projected if item.get("kind") == "quest" and str(item.get("id") or "") in source_ids]
        if not items:
            items = [item for item in rows if str(item.get("trip_id") or "") == trip_id]
        meta = trips.get(trip_id) or {"trip_id": trip_id, "title": "旅行", "status": ""}
        result.append({"trip_id": trip_id, "title": meta["title"], "status": meta.get("status") or "", "items": items})
    return {"badge_id": rule["id"], "title": rule["title"], "rule": rule["rule"], "trips": result}


def list_materials(runtime, owner_id: uuid.UUID, quest_id: uuid.UUID) -> list[dict]:
    """作用：列出该任务已授权的素材。
    输入：runtime、owner_id、quest_id。
    输出：素材字典列表。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                """
                SELECT id, kind, body, rating, allowed_for_journal
                FROM app.quest_materials
                WHERE quest_id = :quest_id AND revoked_at IS NULL
                ORDER BY created_at
                """
            ),
            {"quest_id": quest_id},
        ).mappings().all()
    return [
        {
            "material_id": str(row["id"]),
            "kind": row["kind"],
            "text": row["body"],
            "rating": row["rating"],
            "allowed_for_journal": bool(row["allowed_for_journal"]),
        }
        for row in rows
    ]  # 不含未入账的闲聊


def read_quest(runtime, owner_id: uuid.UUID, quest_id: uuid.UUID) -> dict:
    """作用：读取一条自己的任务。
    输入：runtime、owner_id、quest_id。
    输出：任务字典。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(text("SELECT * FROM app.quests WHERE id = :id"), {"id": quest_id}).mappings().first()
    if row is None:
        raise TripError(404, "NOT_FOUND")
    return _quest_view(row, _json(row["payload"]), row["state"])


def list_badges(runtime, owner_id: uuid.UUID, mode: str) -> dict:
    """作用：列出成就。游戏模式才标记为可展示徽章。
    输入：runtime、owner_id、mode。
    输出：徽章列表，含来源。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text("SELECT rule_id, milestone, title, source_refs, created_at FROM app.awards ORDER BY created_at"),
        ).mappings().all()
    items = []  # 对外列表。成就页只给汇总，不下发个人来源
    for row in rows:
        items.append(
            {
                "rule_id": row["rule_id"],
                "title": row["title"],
                "milestone": int(row["milestone"]),
                "display": mode == "game",  # 其他模式当历史事实
            }
        )
    progress = _badge_progress(runtime, owner_id)
    catalog = []
    earned_n = 0
    for rule in BADGE_CATALOG:
        count = int(progress.get(rule["rule_id"], 0))
        earned = count >= int(rule["goal"])
        if earned:
            earned_n += 1
        status = "earned" if earned else ("progress" if count else "locked")
        catalog.append({**rule, "count": count, "earned": earned, "status": status, "progress": f"{min(count, rule['goal'])}/{rule['goal']}"})
    return {"items": items, "mode": mode, "catalog": catalog, "earned": earned_n, "total": len(BADGE_CATALOG)}


def grant_journal_writer(runtime, owner_id: uuid.UUID, journal_id) -> list[dict]:
    """作用：第一本有内容的手账点亮纸上旅行家。
    输入：runtime、owner_id、journal_id。
    输出：新徽章或空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        return _insert_award(conn, runtime.environment, owner_id, "journal", 1, [{"journal_id": str(journal_id)}])


def current_quest(runtime, owner_id: uuid.UUID, trip_id=None, include_done=False) -> dict | None:
    """作用：伴侣右栏只展示眼前这一项奇遇。
    输入：runtime、owner_id、可选 trip_id。
    输出：任务或空。
    """
    allowed = "('offered','taken','doing','review','done')" if include_done else "('offered','taken','doing','review')"
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        sql = f"SELECT * FROM app.quests WHERE state IN {allowed}"
        params: dict = {}
        if trip_id is not None:
            sql += " AND trip_id = :trip"
            params["trip"] = trip_id
        sql += " ORDER BY presented_at DESC LIMIT 1"
        row = conn.execute(text(sql), params).mappings().first()
    if row is None:
        return None
    return _quest_view(row, _json(row["payload"]), row["state"])


def _quest_feeds_rule(row: dict, rule_id: str) -> bool:
    """作用：这条已完成奇遇是否计入该徽章。
    输入：任务行、rule_id。
    输出：是否贡献。
    """
    scene = str(row.get("scene") or "")
    theme = str(row.get("theme") or "")
    template_id = str(row.get("template_id") or "")
    return {
        "street_observer": scene == "street",
        "coffee": template_id == "cafe_taste",
        "sunset_collector": theme == "sunset" or scene == "sunset",
        "compass": True,
        "moon": theme == "night",
        "bridge": theme == "bridge",
        "dumpling": theme == "snack",
        "market": theme == "market",
        "blossom": theme == "flower",
    }.get(rule_id, False)


def _badge_source_rows(conn, rule_id: str) -> list[dict]:
    """作用：取出计入该徽章的旅行事件。只给记录页用来源回查。
    输入：已绑定用户的连接、rule_id。
    输出：事件字典列表。
    """
    items = []
    if rule_id == "first_departure":
        rows = conn.execute(text("SELECT id, title, status FROM app.trips WHERE status = 'ended'")).mappings().all()
        return [{"kind": "visit", "id": str(row["id"]), "trip_id": str(row["id"]), "title": row["title"] or "旅行结束", "text": "已确认结束", "at": "", "in_journal": False} for row in rows]
    if rule_id == "journal":
        rows = conn.execute(text("SELECT id, trip_id, title, current_revision FROM app.journals")).mappings().all()
        return [{"kind": "journal", "id": str(row["id"]), "trip_id": str(row["trip_id"] or ""), "title": row["title"] or "手账", "text": f"修订 {row['current_revision']}", "at": "", "in_journal": True} for row in rows]
    if rule_id == "train":
        rows = conn.execute(text("SELECT id, trip_id, place_id, note, occurred_at FROM app.trip_events WHERE kind = 'train' ORDER BY occurred_at")).mappings().all()
        return [{"kind": "visit", "id": str(row["id"]), "trip_id": str(row["trip_id"]), "title": row["place_id"] or "乘车", "text": row["note"] or "", "at": row["occurred_at"].isoformat() if row["occurred_at"] else "", "in_journal": False} for row in rows]
    sql = "SELECT id, trip_id, template_id, theme, scene, state, completed_at, payload FROM app.quests WHERE state = 'done'"
    params: dict = {}
    if rule_id == "street_observer":
        sql += " AND scene = 'street'"
    elif rule_id == "coffee":
        sql += " AND template_id = 'cafe_taste'"
    elif rule_id == "sunset_collector":
        sql += " AND (theme = 'sunset' OR scene = 'sunset')"
    elif rule_id == "moon":
        sql += " AND theme = 'night'"
    elif rule_id == "bridge":
        sql += " AND theme = 'bridge'"
    elif rule_id == "dumpling":
        sql += " AND theme = 'snack'"
    elif rule_id == "market":
        sql += " AND theme = 'market'"
    elif rule_id == "blossom":
        sql += " AND theme = 'flower'"
    elif rule_id != "compass":
        return []
    rows = conn.execute(text(sql + " ORDER BY completed_at"), params).mappings().all()
    for row in rows:
        payload = _json(row["payload"])
        items.append(
            {
                "kind": "quest",
                "id": str(row["id"]),
                "trip_id": str(row["trip_id"] or ""),
                "title": payload.get("prompt") or row["template_id"],
                "text": "",
                "state": row["state"],
                "at": row["completed_at"].isoformat() if row["completed_at"] else "",
                "in_journal": False,
            }
        )
    return items


def _badge_progress(runtime, owner_id) -> dict:
    """作用：按当前事实重算进度，删除来源后会下降。
    输入：runtime、owner_id。
    输出：rule_id 到数量。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        closed = conn.execute(text("SELECT count(*) FROM app.trips WHERE status = 'ended'")).scalar_one()
        streets = conn.execute(text("SELECT count(DISTINCT template_id) FROM app.quests WHERE scene = 'street' AND state = 'done'")).scalar_one()
        sunsets = conn.execute(
            text(
                """
                SELECT count(DISTINCT q.payload->>'place_id')
                FROM app.quest_materials m
                JOIN app.quests q ON q.id = m.quest_id
                WHERE m.kind = 'sunset' AND m.revoked_at IS NULL AND q.state = 'done'
                """
            )
        ).scalar_one()
        journals = conn.execute(text("SELECT count(*) FROM app.journals")).scalar_one()
        coffee = conn.execute(text("SELECT count(*) FROM app.quests WHERE template_id = 'cafe_taste' AND state = 'done'")).scalar_one()
        cities = conn.execute(text("SELECT count(DISTINCT payload->>'city') FROM app.quests WHERE state = 'done' AND payload->>'city' IS NOT NULL")).scalar_one()
        trains = conn.execute(text("SELECT count(*) FROM app.trip_events WHERE kind = 'train'")).scalar_one()
        nights = conn.execute(text("SELECT count(DISTINCT (completed_at::date)) FROM app.quests WHERE theme = 'night' AND state = 'done' AND completed_at IS NOT NULL")).scalar_one()
        bridges = conn.execute(text("SELECT count(DISTINCT template_id) FROM app.quests WHERE theme = 'bridge' AND state = 'done'")).scalar_one()
        snacks = conn.execute(text("SELECT count(*) FROM app.quests WHERE theme = 'snack' AND state = 'done'")).scalar_one()
        markets = conn.execute(text("SELECT count(DISTINCT payload->>'place_id') FROM app.quests WHERE theme = 'market' AND state = 'done'")).scalar_one()
        flowers = conn.execute(text("SELECT count(DISTINCT payload->>'place_id') FROM app.quests WHERE theme = 'flower' AND state = 'done'")).scalar_one()
    return {
        "first_departure": int(closed or 0),
        "street_observer": int(streets or 0),
        "sunset_collector": int(sunsets or 0),
        "journal": int(journals or 0),
        "coffee": int(coffee or 0),
        "compass": int(cities or 0),
        "train": int(trains or 0),
        "moon": int(nights or 0),
        "bridge": int(bridges or 0),
        "dumpling": int(snacks or 0),
        "market": int(markets or 0),
        "blossom": int(flowers or 0),
    }


def close_trip(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, key: str) -> dict:
    """作用：确认结束一次旅行并尝试发放初次启程。
    输入：runtime、owner_id、trip_id、幂等键。
    输出：旅行状态和本次成就。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")
    digest = request_hash({"trip_id": str(trip_id), "action": "close"})  # 指纹
    replay = _replay(runtime, owner_id, CLOSE_SCOPE, key, digest)
    if replay is not None:
        return replay
    awards = []  # 新徽章
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        trip = conn.execute(text("SELECT id, status FROM app.trips WHERE id = :id"), {"id": trip_id}).first()
        if trip is None:
            raise TripError(404, "NOT_FOUND")
        conn.execute(text("UPDATE app.trips SET status = 'ended' WHERE id = :id"), {"id": trip_id})
        awards = _insert_award(conn, runtime.environment, owner_id, "first_departure", 1, [{"trip_id": str(trip_id)}])
        _save_idempotency(conn, runtime.environment, owner_id, CLOSE_SCOPE, key, digest, trip_id)
    return {"trip_id": str(trip_id), "status": "ended", "awards": awards, "plan_writes": 0}


def seed_completed(runtime, owner_id: uuid.UUID, template_id: str, when: datetime, trip_id=None) -> str:
    """作用：写入一条历史已完成任务，供里程碑验收。不算当日新奇遇。
    输入：runtime、owner_id、template_id、when、可选 trip_id。
    输出：任务编号字符串。
    """
    item = by_id(template_id)  # 必须是目录里的规则
    if item is None:
        raise TripError(422, "INVALID_INPUT")
    quest_id = uuid.uuid4()
    payload = {"prompt": item["prompt"], "mode": "game", "seeded": True}
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text(
                """
                INSERT INTO app.quests (
                  environment, id, owner_id, trip_id, template_id, theme, scene, state, scope,
                  trigger, minutes, extra_cost_fen, scores, payload, presented_at, completed_at
                )
                VALUES (
                  :environment, :id, :owner, :trip_id, :template_id, :theme, :scene, 'done', 'on_site',
                  'user_request', :minutes, 0, '{}'::jsonb, :payload, :when, :when
                )
                """
            ),
            {
                "environment": runtime.environment,
                "id": quest_id,
                "owner": owner_id,
                "trip_id": None if trip_id is None else uuid.UUID(str(trip_id)),
                "template_id": template_id,
                "theme": item["theme"],
                "scene": item["scene"],
                "minutes": item["minutes"],
                "payload": json.dumps(payload, ensure_ascii=False),
                "when": when,
            },
        )
    return str(quest_id)


def load_history(runtime, owner_id: uuid.UUID, moment: datetime) -> dict:
    """作用：汇总额度、跳过主题和完成模板。
    输入：runtime、owner_id、moment。
    输出：history 字典，给 Skill 使用。
    """
    day = moment.astimezone(ZONE).date()  # 上海日期
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(text("SELECT * FROM app.quests")).mappings().all()  # 当前用户全部任务
        consent = conn.execute(
            text("SELECT enabled FROM app.consents WHERE scope = 'proactive'"),
        ).scalar()  # 没有记录当未授权
        sent_today = conn.execute(
            text(
                """
                SELECT count(*) FROM app.reminders
                WHERE status = 'sent'
                  AND (sent_at AT TIME ZONE 'Asia/Shanghai')::date = :day
                """
            ),
            {"day": day},
        ).scalar_one()  # 主动提醒占用的当日额度
    skipped = {}  # 主题冷却
    shown = {}  # 展示次数
    accepted = {}  # 接受次数
    completed = []  # 已完成模板
    active = 0  # 进行中
    new_today = 0  # 当日新奇遇
    proactive_today = int(sent_today or 0)  # 已发出的提醒
    for row in rows:
        theme = row["theme"]
        shown[theme] = shown.get(theme, 0) + 1
        presented = row["presented_at"]
        if presented is not None and presented.astimezone(ZONE).date() == day:
            new_today += 1
        if row["state"] in ACTIVE:
            active += 1
        if row["state"] == "skipped":
            skipped[theme] = presented  # 一周内同主题不再出现
        if row["state"] in {"taken", "doing", "review", "done"}:
            accepted[theme] = accepted.get(theme, 0) + 1
        if row["state"] == "done":
            completed.append(row["template_id"])
        if row["trigger"] != "user_request" and presented is not None and presented.astimezone(ZONE).date() == day:
            proactive_today += 1  # 主动奇遇同时消耗两种额度
    return {
        "consent": bool(consent),
        "in_quiet": in_quiet(moment),
        "active_count": active,
        "new_today": new_today,
        "proactive_today": proactive_today,
        "skipped_themes": skipped,
        "shown_themes": shown,
        "accepted_themes": accepted,
        "completed_templates": completed,
    }  # 给 suggest 使用


def _present_blind(runtime, owner_id, key, digest, body, context, history, trigger) -> dict:
    """作用：用户主动请求盲盒时先核路线，不能核实则退回原地观察。
    输入：runtime 与展示所需参数。
    输出：盲盒建议或原地建议。
    """
    check = feasible(context)  # Planner 只读
    if not check["feasible"]:
        result = suggest(context, body.get("preferences") or {}, None, history, trigger)  # 退回现场任务
        extra = [{"template_id": "blind_box", "reason": code} for code in check["reasons"]]
        if result["status"] != "suggested":
            return {
                "status": "empty",
                "quest": None,
                "filtered": (result.get("filtered") or []) + extra,
                "scores": None,
                "plan_writes": 0,
                "network": False,
                "blind_box": "unavailable",
            }
        item = result["item"]  # 原地替代
        quest_id = uuid.uuid4()
        payload = {
            "prompt": item["prompt"],
            "alternative": item["alternative"],
            "allowed_actions": item["allowed_actions"],
            "photo": item.get("photo"),
            "output_type": item.get("output_type"),
            "layer": item.get("layer"),
            "source_ids": item.get("source_ids") or [],
            "mode": body.get("mode") or "natural",
            "blind_box": "unavailable",
        }
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            _insert_quest(
                conn,
                runtime.environment,
                owner_id,
                quest_id,
                body.get("trip_id"),
                item,
                trigger,
                result["scores"],
                payload,
                context["now"],
            )
            _save_idempotency(conn, runtime.environment, owner_id, SUGGEST_SCOPE, key, digest, quest_id)
        view = read_quest(runtime, owner_id, quest_id)
        view["scores"] = result["scores"]
        view["filtered"] = (result.get("filtered") or []) + extra
        view["plan_writes"] = 0
        view["network"] = False
        view["blind_box"] = "unavailable"
        return view
    quest_id = uuid.uuid4()
    payload = hidden_route()  # 揭晓前无名
    payload["mode"] = body.get("mode") or "game"
    payload["prompt"] = "先看时长、费用和返程条件。随时可以揭晓全程。"
    item = {
        "template_id": "blind_box_route",
        "theme": payload["theme"],
        "scene": "street",
        "minutes": payload["minutes"],
        "allowed_actions": ["reveal", "skip"],
        "prompt": payload["prompt"],
        "alternative": "也可以只在原地看一会儿。",
        "output_type": "observation",
        "layer": "poi",
        "source_ids": ["rule_blind_1"],
        "photo": None,
    }
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text(
                """
                INSERT INTO app.quests (
                  environment, id, owner_id, trip_id, template_id, theme, scene, state, scope,
                  trigger, minutes, extra_cost_fen, scores, payload, presented_at
                )
                VALUES (
                  :environment, :id, :owner, :trip_id, :template_id, :theme, :scene, 'offered', 'blind_box',
                  :trigger, :minutes, 0, '{}'::jsonb, :payload, :when
                )
                """
            ),
            {
                "environment": runtime.environment,
                "id": quest_id,
                "owner": owner_id,
                "trip_id": None if not body.get("trip_id") else uuid.UUID(str(body["trip_id"])),
                "template_id": item["template_id"],
                "theme": item["theme"],
                "scene": item["scene"],
                "trigger": trigger,
                "minutes": item["minutes"],
                "payload": json.dumps(payload, ensure_ascii=False),
                "when": context["now"],
            },
        )
        _save_idempotency(conn, runtime.environment, owner_id, SUGGEST_SCOPE, key, digest, quest_id)
    view = read_quest(runtime, owner_id, quest_id)
    view["plan_writes"] = 0
    view["network"] = False
    view["scores"] = None
    return view


def _insert_quest(conn, environment, owner_id, quest_id, trip_id, item, trigger, scores, payload, when) -> None:
    """作用：把展示后的建议写成已推荐。
    输入：连接和任务字段。
    输出：无。
    """
    conn.execute(
        text(
            """
            INSERT INTO app.quests (
              environment, id, owner_id, trip_id, template_id, theme, scene, state, scope,
              trigger, minutes, extra_cost_fen, scores, payload, presented_at
            )
            VALUES (
              :environment, :id, :owner, :trip_id, :template_id, :theme, :scene, 'offered', 'on_site',
              :trigger, :minutes, :cost, :scores, :payload, :when
            )
            """
        ),
        {
            "environment": environment,
            "id": quest_id,
            "owner": owner_id,
            "trip_id": None if not trip_id else uuid.UUID(str(trip_id)),
            "template_id": item["template_id"],
            "theme": item["theme"],
            "scene": item["scene"],
            "trigger": trigger,
            "minutes": item["minutes"],
            "cost": int(item.get("extra_cost_fen") or 0),
            "scores": json.dumps(scores or {}, ensure_ascii=False),
            "payload": json.dumps(payload, ensure_ascii=False),
            "when": when,
        },
    )


def _grant_on_complete(conn, environment, owner_id, row, moment) -> list[dict]:
    """作用：按已完成任务重算可发放的成就。重复完成不会多行。
    输入：conn、environment、owner_id、任务行、moment。
    输出：这次新插入的徽章。
    """
    awards = []  # 本次新增
    if row["scene"] == "street":
        done = conn.execute(
            text("SELECT DISTINCT template_id FROM app.quests WHERE scene = 'street' AND state = 'done'"),
        ).scalars().all()  # 不同街景模板
        if len(done) >= 5:
            refs = [{"template_id": name} for name in done]
            awards.extend(_insert_award(conn, environment, owner_id, "street_observer", 5, refs))
    places = conn.execute(
        text(
            """
            SELECT DISTINCT q.payload->>'place_id'
            FROM app.quest_materials m
            JOIN app.quests q ON q.environment = m.environment AND q.id = m.quest_id
            WHERE m.kind = 'sunset' AND m.revoked_at IS NULL AND q.state = 'done'
            """
        )
    ).scalars().all()  # 三个不同已确认地点的日落
    places = [item for item in places if item]
    if len(places) >= 3:
        awards.extend(_insert_award(conn, environment, owner_id, "sunset_collector", 3, [{"place_id": item} for item in places]))
    if row["template_id"] == "cafe_taste":
        awards.extend(_insert_award(conn, environment, owner_id, "coffee", 1, [{"quest_id": str(row["id"])}]))
    return awards


def _insert_award(conn, environment, owner_id, rule_id, milestone, sources) -> list[dict]:
    """作用：按唯一约束插入成就。已有则返回空。
    输入：连接、归属、规则、里程碑和来源。
    输出：新插入时含一条，否则空列表。
    """
    title, _need = BADGES[rule_id]
    award_id = uuid.uuid4()
    try:
        with conn.begin_nested():  # 唯一冲突只回滚这一条
            conn.execute(
                text(
                    """
                    INSERT INTO app.awards (
                      environment, id, owner_id, rule_id, milestone, title, source_refs
                    )
                    VALUES (:environment, :id, :owner, :rule_id, :milestone, :title, :refs)
                    """
                ),
                {
                    "environment": environment,
                    "id": award_id,
                    "owner": owner_id,
                    "rule_id": rule_id,
                    "milestone": milestone,
                    "title": title,
                    "refs": json.dumps(sources, ensure_ascii=False),
                },
            )
    except IntegrityError:
        return []  # 已经发过
    return [{"rule_id": rule_id, "title": title, "milestone": milestone, "award_id": str(award_id)}]


def _transit(state: str, target: str) -> str:
    """作用：检查状态是否允许到达目标。
    输入：state 为当前；target 为动作结果。
    输出：目标状态。非法时抛出 INVALID_STATE。
    """
    allowed = {
        "skipped": {"offered"},
        "cancelled": {"taken", "doing", "review", "done"},
        "taken": {"offered"},
        "doing": {"taken"},
        "review": {"doing"},
        "done": {"review", "doing", "taken"},
    }  # 终态不可再发奖之外的流转在调用方处理
    if state == target:
        return state  # 幂等完成
    if state not in allowed.get(target, set()):
        raise TripError(422, "INVALID_STATE")
    return target


def _quest_view(row, payload: dict, state: str) -> dict:
    """作用：把任务行收成接口对象。
    输入：row、payload、state。
    输出：字典。
    """
    return {
        "status": "suggested" if state == "offered" else state,
        "quest_id": str(row["id"]),
        "state": state,
        "template_id": row["template_id"],
        "theme": row["theme"],
        "scene": row["scene"],
        "scope": row["scope"],
        "minutes": int(row["minutes"]),
        "extra_cost_fen": int(row["extra_cost_fen"]),
        "requires_plan_change": False,
        "prompt": payload.get("prompt"),
        "allowed_actions": payload.get("allowed_actions") or ["reply_only", "skip"],
        "photo": payload.get("photo"),
        "scores": _json(row["scores"]) if row.get("scores") is not None else None,
        "route": {
            "revealed": bool(payload.get("revealed")),
            "minutes": payload.get("minutes"),
            "extra_cost_fen": payload.get("extra_cost_fen"),
            "intensity": payload.get("intensity"),
            "return_condition": payload.get("return_condition"),
            "stops": payload.get("stops") or [],
        } if row["scope"] == "blind_box" else None,
        "plan_writes": 0,
        "network": False,
    }


def _replay(runtime, owner_id, scope, key, digest):
    """作用：同键同文则读回结果，异文拒绝。
    输入：runtime、owner_id、scope、key、digest。
    输出：旧结果或空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        existing = conn.execute(
            text("SELECT result_ref, request_hash FROM app.idempotency WHERE scope = :scope AND key = :key"),
            {"scope": scope, "key": key},
        ).first()
    if existing is None:
        return None
    if existing[1] != digest:
        raise TripError(409, "IDEMPOTENCY_MISMATCH")
    if existing[0] is None:
        return {"status": "empty", "quest": None, "items": [], "joined": False, "plan_writes": 0, "network": False}
    if scope == MATERIAL_SCOPE:
        items = list_materials(runtime, owner_id, existing[0])
        joined = any(item.get("allowed_for_journal") for item in items)
        return {"items": items, "joined": joined}
    if scope == CLOSE_SCOPE:
        return {"trip_id": str(existing[0]), "status": "ended", "awards": [], "plan_writes": 0}
    view = read_quest(runtime, owner_id, existing[0])
    view["awards"] = []  # 重放不再发奖
    view["plan_writes"] = 0
    view["network"] = False
    return view


def _save_idempotency(conn, environment, owner_id, scope, key, digest, result_ref) -> None:
    """作用：记下本次写入的幂等行。
    输入：连接和幂等字段。
    输出：无。
    """
    conn.execute(
        text(
            """
            INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
            VALUES (:environment, :id, :owner, :scope, :key, :digest, :ref)
            """
        ),
        {
            "environment": environment,
            "id": uuid.uuid4(),
            "owner": owner_id,
            "scope": scope,
            "key": key,
            "digest": digest,
            "ref": result_ref,
        },
    )


def _store_json_idempotency(runtime, owner_id, scope, key, digest, _payload) -> None:
    """作用：空素材也留下幂等记录。
    输入：runtime 与幂等字段。
    输出：无。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        _save_idempotency(conn, runtime.environment, owner_id, scope, key, digest, None)


def _json(value):
    """作用：把 jsonb 收成字典。
    输入：value 为驱动返回值。
    输出：字典或列表。
    """
    if value is None:
        return {}
    if isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def _empty(reason: str) -> dict:
    """作用：返回不入库的空建议。
    输入：reason 为原因码。
    输出：empty 字典。
    """
    return {
        "status": "empty",
        "quest": None,
        "filtered": [{"template_id": "*", "reason": reason}],
        "scores": None,
        "plan_writes": 0,
        "network": False,
    }
