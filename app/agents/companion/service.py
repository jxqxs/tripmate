"""一轮对话的编排。

顺序固定为：核对幂等键、用规则识别意图、调用模型拿可丢弃的草稿、
用角色模板生成可见短句、把引用写入图、最后才把消息提交进数据库。
用户原话只进消息表，不进图检查点。
"""
import json  # 卡片按 JSON 存进消息，读回时仍是字典
import re  # 从「请安静到 22:30」里抽出钟点
import uuid  # 线程、轮次都由服务端生成
from datetime import datetime, timedelta  # 疲惫固定加 120 分钟
from zoneinfo import ZoneInfo  # 业务日期和静默都用 Asia/Shanghai

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.agents.companion.graph import persist, read_state
from app.agents.companion.persona import compose, detect_intent
from app.ai.gateway import execute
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
    digest = request_hash(
        {
            "text": spoken,  # 去掉空白后的原话
            "persona": persona_name,  # 换角色也算另一句话
            "trip_id": None if trip_id is None else str(trip_id),  # 编号用字符串，保证同一请求哈希稳定
            "thread_id": None if thread_id is None else str(thread_id),  # 补上线程编号会得到另一个指纹
        }
    )  # 同一幂等键必须配同一个指纹
    existing = _existing(runtime.engine, owner_id, runtime.environment, key)  # 查这个用户以前是否用过同一键
    if existing is not None:
        if existing[1] != digest:
            raise TripError(409, "IDEMPOTENCY_MISMATCH")  # 同一键配了不同正文，不能偷偷覆盖上一次
        return _replay(runtime, owner_id, existing[0])  # 正文相同就直接读回，不再调用模型
    if trip_id is not None and read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")  # 旅行不存在或不属于自己。不创建一条挂在别人行程上的对话
    moment = now_of(runtime)  # 疲惫和安静的起算点。测试里这是被冻住的钟
    intent = detect_intent(spoken)  # 规则先定意图，模型不能把闲聊改判成可以下单
    prepared = _prepare(runtime, owner_id, thread_id, trip_id, persona_name, intent, spoken, moment)  # 锁线程、更新疲惫或安静，并取出事实卡
    model = await execute(
        runtime,
        owner_id,
        {
            "task": "chat",  # 对话额度用 chat 这一行。每一轮单独一个根任务
            "operation": "plan" if len(spoken) > 80 else "short",  # 短句走 flash，超过 80 字才换 plan
            "operation_id": f"turn-{uuid.uuid4().hex}",  # 每轮一个新的操作号。重放由上面的幂等键负责，不靠它
            "text": spoken,  # 送进网关做草稿。网关追踪会按哨兵规则丢掉原文
            "allowed_ids": prepared["refs"],  # 模型只能引用这次准备好的事实卡编号
            "root_run_id": uuid.uuid4(),  # 新的根任务，避免五轮对话挤在 chat 的 2 次额度里
        },
    )
    draft = ""  # 网关没给正文时，角色层按空草稿处理
    if model.get("output"):
        draft = str(model["output"].get("text") or "")  # 只取文本。数字或下单字样会在 compose 里被丢掉
    text_out, card, action, fact_check = compose(
        personas[persona_name], intent if intent != "recover" else "chat", prepared["fatigue_on"], prepared["proposal_kind"], prepared["card"], draft
    )  # 可见句子来自模板。恢复意图按普通闲聊措辞
    if model.get("status") not in {None, "ok"} and fact_check == "passed":
        fact_check = model["status"]  # 额度降级等状态盖过“通过”，但不改已经选好的句子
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
    seq = _commit(runtime, owner_id, prepared["thread_id"], persona_name, spoken, text_out, card, turn_id, fact_check, action, digest, key, prepared["source_id"])  # 用户句、搭子句和幂等键一起提交
    return _view(prepared["thread_id"], turn_id, seq, persona_name, text_out, card, action, fact_check, prepared["refs"])  # 返回可见句子和公开卡片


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
                WHERE environment = :environment AND thread_id = :thread_id
                """
            ),  # 没有摘要时从第 1 条开始。有摘要时，小于等于这个序号的消息不再返回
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
                WHERE environment = :environment AND thread_id = :thread_id AND source_id <> ''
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
            {"seq": row["seq"], "role": row["role"], "text": row["body"], "persona": row["persona"], "card": row["card_json"]}  # 卡片原样带回，刷新后仍在
            for row in rows
        ],
        "summary_sources": list(sources),  # 被折叠消息所依据的事实来源
        "graph": graph_state,  # 最近一次写入的意图、修订号和已用轮次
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
        if thread_id is None:
            thread_id = uuid.uuid4()  # 第一句没有线程，这里新建
            conn.execute(
                text(
                    """
                    INSERT INTO app.threads (environment, id, owner_id, persona, trip_id)
                    VALUES (:environment, :id, :owner_id, :persona, :trip_id)
                    """
                ),  # 归属来自会话，不来自请求体
                {"environment": runtime.environment, "id": thread_id, "owner_id": owner_id, "persona": persona_name, "trip_id": trip_id},
            )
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


def _replay(runtime, owner_id, turn_id) -> dict | None:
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
    return _view(turn["thread_id"], turn["id"], turn["seq"], turn["persona"], message["body"], card, turn["action"], turn["fact_check"], refs)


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
