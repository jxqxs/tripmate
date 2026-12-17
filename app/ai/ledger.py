"""用量预留。先锁当日额度，再锁根任务，提交成功后才允许发送。"""
import hashlib  # HMAC 用 SHA-256，不把用户编号原文放进 Redis 键
import hmac  # 用会话密钥给用户编号做摘要
import uuid  # 根任务和尝试都是 UUID
from datetime import datetime  # 当日额度按上海时区的日期切分
from zoneinfo import ZoneInfo  # 固定 Asia/Shanghai，不跟服务器时区走

from redis.exceptions import RedisError  # Redis 不可用时新请求要变成 503
from sqlalchemy import text  # 额度更新用条件 UPDATE，成功与否看 RETURNING
from sqlalchemy.exc import IntegrityError, OperationalError  # 唯一冲突和数据库中断分开处理

from app.services.cache import redis_ready  # 先探活，再 SET NX
from app.services.trips import TripError, bind_user  # 统一错误，以及把当前用户写进行级安全上下文

# 操作落到哪一列额度。短对话、规划和看图共用文本列
KINDS = {"short": "text", "plan": "text", "vision": "text", "embed": "embed", "art": "art"}


class Denied(Exception):
    """额度不足。事务回滚，不保留这次预留。"""


def lease_key(secret: str, environment: str, owner_id: uuid.UUID, operation_id: str) -> str:
    """作用：拼出这次操作的 Redis 租约键，键里只有用户编号的摘要。
    输入：secret 为会话密钥；environment 为环境；owner_id 为用户；operation_id 为操作号。
    输出：租约键字符串。
    """
    digest = hmac.new(secret.encode(), str(owner_id).encode(), hashlib.sha256).hexdigest()  # 同一用户在同一密钥下摘要稳定
    return f"tm:v5:{environment}:budget:{digest}:{operation_id}"  # 环境和操作号分开，fixture 不会挡住 live


def start_attempt(engine, redis, secret: str, environment: str, owner_id: uuid.UUID, task: str, operation: str, operation_id: str, root_run_id: uuid.UUID | None, catalog) -> dict:
    """作用：为新操作扣一次额度并占住租约。终态重放不扣减也不发送。
    输入：engine、redis、secret 为依赖；environment、owner_id 定位用户；task 与 operation 决定额度列；operation_id 为重放键；root_run_id 可空；catalog 为额度配置。
    输出：含 mode 的字典：ready、replay、busy 或 degraded。Redis 不可用时抛出 503。
    """
    key = lease_key(secret, environment, owner_id, operation_id)  # 这个操作当前有没有人占着
    current = read_operation(engine, environment, owner_id, operation_id)  # 数据库里是否已经有这次操作
    if current and current["status"] == "held" and not _lease_alive(redis, key):
        # 预留还停在 held，但租约已经过期。不能判断上次发送有没有扣费，先标成未知
        mark_unknown(engine, environment, owner_id, operation_id)
        current = read_operation(engine, environment, owner_id, operation_id)  # 重新读，状态已经变成 billing_unknown
    if current and current["status"] != "held":
        return {"mode": "replay", **current}  # 终态重放：不扣额度，也不发送
    if current and current["status"] == "held":
        return {"mode": "busy", **current}  # 租约还在，另一个请求正在处理同一操作
    if not redis_ready(redis):
        raise TripError(503, "DEPENDENCY_UNAVAILABLE", retryable=True)  # 新请求没有租约就不能开始
    try:
        acquired = bool(redis.set(key, "1", nx=True, ex=45))  # 45 秒内只有一个请求能拿到这个操作
    except RedisError as exc:
        raise TripError(503, "DEPENDENCY_UNAVAILABLE", retryable=True) from exc  # 写入租约失败，不进数据库
    if not acquired:
        # 别人刚刚占住。如果数据库已经有终态，就按重放；否则告诉调用方正在处理
        current = read_operation(engine, environment, owner_id, operation_id)
        if current and current["status"] != "held":
            return {"mode": "replay", **current}
        return {"mode": "busy", "status": "held", "root_run_id": root_run_id or uuid.uuid4(), "attempt_id": None, "model": catalog.models[operation], "error_code": None, "cost_cny": None}
    root_run_id = root_run_id or uuid.uuid4()  # 调用方没指定根任务时新建一个
    attempt_id = uuid.uuid4()  # 这一次尝试自己的编号
    model = catalog.models[operation]  # 模型名来自配置
    try:
        with engine.begin() as conn:  # 当日额度和根任务额度在同一个事务里
            bind_user(conn, owner_id, environment)  # 行级安全只看见这个用户、这个环境
            _consume(conn, environment, owner_id, root_run_id, task, operation, catalog)  # 先当日，再根任务。不够就抛 Denied
            conn.execute(
                text(
                    """
                    INSERT INTO app.usage_holds
                      (environment, owner_id, operation_id, root_run_id, status, attempt_count, held_fen)
                    VALUES
                      (:environment, :owner_id, :operation_id, :root_run_id, 'held', 1, NULL)
                    """
                ),  # 第一次尝试。held_fen 为空，因为还没有价格
                _ids(environment, owner_id, operation_id, root_run_id),
            )
            _insert_ledger(conn, environment, owner_id, root_run_id, operation_id, operation, model, attempt_id, 1)  # 账本第 1 次，成本空
    except Denied:
        _release(redis, key)  # 额度不够，把刚占的租约还回去
        return {"mode": "degraded", "status": "degraded", "root_run_id": root_run_id, "attempt_id": None, "model": model, "error_code": "BUDGET", "cost_cny": None}
    except IntegrityError:
        _release(redis, key)  # 唯一键冲突说明另一个事务先写入了。释放租约后按现况返回
        current = read_operation(engine, environment, owner_id, operation_id)
        if current and current["status"] != "held":
            return {"mode": "replay", **current}
        return {"mode": "busy", "status": "held", "root_run_id": root_run_id, "attempt_id": None, "model": model, "error_code": None, "cost_cny": None}
    except OperationalError as exc:
        _release(redis, key)  # 数据库中断。不留下这把租约
        raise TripError(503, "DEPENDENCY_UNAVAILABLE", retryable=True) from exc
    return {"mode": "ready", "status": "held", "root_run_id": root_run_id, "attempt_id": attempt_id, "attempt_no": 1, "model": model, "error_code": None, "cost_cny": None}  # 可以发送


def charge_next(engine, environment: str, owner_id: uuid.UUID, task: str, operation: str, operation_id: str, root_run_id: uuid.UUID, catalog) -> tuple[uuid.UUID, int] | None:
    """作用：为同一次操作的下一次尝试再扣额度。
    输入：engine、environment、owner_id 定位账本；task、operation 决定额度列；operation_id 与 root_run_id 定位预留；catalog 为上限。
    输出：新的尝试编号和尝试号。额度用尽时为空。
    """
    attempt_id = uuid.uuid4()  # 新尝试的编号。扣不到额度时这个编号不会入库
    try:
        with engine.begin() as conn:
            bind_user(conn, owner_id, environment)  # 同一用户、同一环境
            _consume(conn, environment, owner_id, root_run_id, task, operation, catalog)  # 再占一次当日和根任务额度
            row = conn.execute(
                text(
                    """
                    SELECT attempt_count FROM app.usage_holds
                    WHERE environment = :environment AND owner_id = :owner_id AND operation_id = :operation_id
                    FOR UPDATE
                    """
                ),  # 锁住这行，避免两次重试拿到同一个尝试号
                _ids(environment, owner_id, operation_id, root_run_id),
            ).one()
            attempt_no = int(row.attempt_count) + 1  # 下一次尝试号
            conn.execute(
                text(
                    """
                    UPDATE app.usage_holds
                    SET attempt_count = :attempt_no, status = 'held', updated_at = now()
                    WHERE environment = :environment AND owner_id = :owner_id AND operation_id = :operation_id
                    """
                ),  # 预留回到 held，次数加一
                {**_ids(environment, owner_id, operation_id, root_run_id), "attempt_no": attempt_no},
            )
            _insert_ledger(conn, environment, owner_id, root_run_id, operation_id, operation, catalog.models[operation], attempt_id, attempt_no)  # 新的一行账本
    except (Denied, IntegrityError):
        return None  # 没有额度，或预留行对不上。调用方停止发送
    return attempt_id, attempt_no  # 新的尝试可以发出去


def settle_attempt(engine, environment: str, owner_id: uuid.UUID, attempt_id: uuid.UUID, status: str, error_code: str | None, input_tokens: int | None, output_tokens: int | None) -> None:
    """作用：只结算这一次账本尝试，不改预留、不释放租约。
    输入：engine、environment、owner_id 定位行；attempt_id 为尝试；status 与 error_code 为结果；input_tokens、output_tokens 为用量。
    输出：无。成本写成空。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        conn.execute(
            text(
                """
                UPDATE app.usage_ledger
                SET status = :status, error_code = :error_code,
                    input_tokens = :input_tokens, output_tokens = :output_tokens, cost_cny = NULL
                WHERE environment = :environment AND attempt_id = :attempt_id
                """
            ),  # 成本再次写成空，避免别处误填 0
            {
                "environment": environment,  # 环境
                "owner_id": owner_id,  # 行级安全上下文需要它，即使这条 SQL 没直接引用
                "attempt_id": attempt_id,  # 只更新这一次尝试
                "status": status,  # not_sent 或 rate_limited
                "error_code": error_code,  # 与状态同名的错误码
                "input_tokens": input_tokens,  # 可能为空
                "output_tokens": output_tokens,  # 可能为空
            },
        )


def close_hold(engine, redis, secret: str, environment: str, owner_id: uuid.UUID, operation_id: str, attempt_id: uuid.UUID, status: str, error_code: str | None, input_tokens: int | None, output_tokens: int | None, duration_ms: int) -> None:
    """作用：把最后一次尝试和预留收成同一状态，并释放租约。
    输入：engine、redis、secret 用于结算和删键；其余参数同一次操作的最终状态、用量和耗时。
    输出：无。成本写成空。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        conn.execute(
            text(
                """
                UPDATE app.usage_ledger
                SET status = :status, error_code = :error_code, input_tokens = :input_tokens,
                    output_tokens = :output_tokens, duration_ms = :duration_ms, cost_cny = NULL
                WHERE environment = :environment AND attempt_id = :attempt_id
                """
            ),  # 最后一次尝试写入最终状态和耗时
            {
                "environment": environment,
                "owner_id": owner_id,
                "attempt_id": attempt_id,
                "status": status,  # ok、degraded、interrupted 等
                "error_code": error_code,  # 成功时为空
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "duration_ms": duration_ms,  # 从进入网关到结算的毫秒数
            },
        )
        conn.execute(
            text(
                """
                UPDATE app.usage_holds
                SET status = :status, updated_at = now()
                WHERE environment = :environment AND owner_id = :owner_id AND operation_id = :operation_id
                """
            ),  # 预留和账本用同一个最终状态
            {"environment": environment, "owner_id": owner_id, "operation_id": operation_id, "status": status},
        )
    _release(redis, lease_key(secret, environment, owner_id, operation_id))  # 数据库提交成功后再放租约


def mark_unknown(engine, environment: str, owner_id: uuid.UUID, operation_id: str) -> None:
    """作用：租约过期仍停在预留时，把操作标成无法判断是否扣费。
    输入：engine、environment、owner_id、operation_id 定位这一次操作。
    输出：无。已成功的账本行不改。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        conn.execute(
            text(
                """
                UPDATE app.usage_holds SET status = 'billing_unknown', updated_at = now()
                WHERE environment = :environment AND owner_id = :owner_id AND operation_id = :operation_id
                """
            ),  # 预留不再是 held，后续请求会走重放
            {"environment": environment, "owner_id": owner_id, "operation_id": operation_id},
        )
        conn.execute(
            text(
                """
                UPDATE app.usage_ledger
                SET status = 'billing_unknown', error_code = 'billing_unknown', cost_cny = NULL
                WHERE environment = :environment AND owner_id = :owner_id AND operation_id = :operation_id AND status = 'held'
                """
            ),  # 只改还停在 held 的行。已经 ok 的批次保留
            {"environment": environment, "owner_id": owner_id, "operation_id": operation_id},
        )


def set_hold(engine, environment: str, owner_id: uuid.UUID, operation_id: str, status: str) -> None:
    """作用：只改预留状态，不动已经成功的账本行。
    输入：engine、environment、owner_id、operation_id 定位预留；status 为新状态。
    输出：无。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        conn.execute(
            text(
                """
                UPDATE app.usage_holds
                SET status = :status, updated_at = now()
                WHERE environment = :environment AND owner_id = :owner_id AND operation_id = :operation_id
                """
            ),
            {"environment": environment, "owner_id": owner_id, "operation_id": operation_id, "status": status},
        )


def mark_trace_failure(engine, environment: str, owner_id: uuid.UUID, attempt_id: uuid.UUID) -> None:
    """作用：追踪写不出去时只补错误码，不改回答状态。
    输入：engine、environment、owner_id 定位账本；attempt_id 为这一次尝试。
    输出：无。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        conn.execute(
            text(
                """
                UPDATE app.usage_ledger
                SET error_code = 'trace_export_failed'
                WHERE environment = :environment AND attempt_id = :attempt_id
                """
            ),
            {"environment": environment, "owner_id": owner_id, "attempt_id": attempt_id},
        )


def read_operation(engine, environment: str, owner_id: uuid.UUID, operation_id: str) -> dict | None:
    """作用：读取一次操作的预留和最新账本行。
    输入：engine、environment、owner_id、operation_id 定位这一次操作。
    输出：状态字典。没有预留时为空。读到的 0 成本会改回空。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        hold = conn.execute(
            text(
                """
                SELECT status, root_run_id FROM app.usage_holds
                WHERE environment = :environment AND owner_id = :owner_id AND operation_id = :operation_id
                """
            ),  # 预留是这次操作的总状态
            {"environment": environment, "owner_id": owner_id, "operation_id": operation_id},
        ).mappings().first()
        if hold is None:
            return None  # 还没开始过
        ledger = conn.execute(
            text(
                """
                SELECT attempt_id, model, error_code, cost_cny, attempt_no
                FROM app.usage_ledger
                WHERE environment = :environment AND owner_id = :owner_id AND operation_id = :operation_id
                ORDER BY attempt_no DESC
                LIMIT 1
                """
            ),  # 取最后一次尝试，重放时用它的模型名和错误码
            {"environment": environment, "owner_id": owner_id, "operation_id": operation_id},
        ).mappings().first()
    cost = None if ledger is None else ledger["cost_cny"]  # 没有账本行就没有费用
    if cost == 0:
        cost = None  # 历史行如果写成了 0，读出来也改回未知，不把 0 当成免费
    return {
        "status": hold["status"],  # held、ok、degraded、billing_unknown 等
        "root_run_id": hold["root_run_id"],  # 额度挂在这个根任务上
        "attempt_id": None if ledger is None else ledger["attempt_id"],
        "model": None if ledger is None else ledger["model"],
        "error_code": None if ledger is None else ledger["error_code"],
        "attempt_no": 0 if ledger is None else ledger["attempt_no"],  # 没有账本时尝试号用 0
        "cost_cny": cost,  # 当前实现里始终是空
    }


def _consume(conn, environment: str, owner_id: uuid.UUID, root_run_id: uuid.UUID, task: str, operation: str, catalog) -> None:
    """作用：在已绑定用户的事务里扣当日额度和根任务额度。
    输入：conn 为已绑定事务；environment、owner_id、root_run_id 定位两张额度表；task、operation、catalog 决定加哪一列。
    输出：无。任一列加不上时抛出 Denied。
    """
    kind = KINDS[operation]  # text、embed 或 art
    text_limit, tool_limit, embed_limit, art_limit = catalog.budgets[task]  # 这个任务的四列上限
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date()  # 当天，过了上海零点就换一行
    conn.execute(
        text(
            """
            INSERT INTO app.run_budgets (
              environment, root_run_id, owner_id, task, text_limit, tool_limit, embed_limit, art_limit
            ) VALUES (
              :environment, :root_run_id, :owner_id, :task, :text_limit, :tool_limit, :embed_limit, :art_limit
            )
            ON CONFLICT (environment, root_run_id) DO NOTHING
            """
        ),  # 根任务第一次出现时写入上限。之后换任务名也不会改已有上限
        {
            "environment": environment,
            "root_run_id": root_run_id,
            "owner_id": owner_id,
            "task": task,
            "text_limit": text_limit,
            "tool_limit": tool_limit,
            "embed_limit": embed_limit,
            "art_limit": art_limit,
        },
    )
    conn.execute(
        text(
            """
            INSERT INTO app.daily_usage (environment, owner_id, day)
            VALUES (:environment, :owner_id, :day)
            ON CONFLICT (environment, owner_id, day) DO NOTHING
            """
        ),  # 今天第一笔时插入。用量列默认 0
        {"environment": environment, "owner_id": owner_id, "day": day},
    )
    if kind == "embed":
        daily = conn.execute(
            text(
                """
                UPDATE app.daily_usage
                SET embedding_used = embedding_used + 1
                WHERE environment = :environment AND owner_id = :owner_id AND day = :day
                  AND embedding_used < :limit
                RETURNING embedding_used
                """
            ),  # 没返回行就是当天向量次数已经到顶
            {"environment": environment, "owner_id": owner_id, "day": day, "limit": catalog.daily_embedding},
        ).first()
        budget = conn.execute(
            text(
                """
                UPDATE app.run_budgets
                SET embed_used = embed_used + 1
                WHERE environment = :environment AND root_run_id = :root_run_id AND embed_used < embed_limit
                RETURNING embed_used
                """
            ),  # 根任务的向量列。上限来自插入时的那一行
            {"environment": environment, "root_run_id": root_run_id},
        ).first()
    elif kind == "art":
        daily = conn.execute(
            text(
                """
                UPDATE app.daily_usage
                SET generation_used = generation_used + 1
                WHERE environment = :environment AND owner_id = :owner_id AND day = :day
                  AND generation_used < :limit
                RETURNING generation_used
                """
            ),  # 生图计入每日生成次数
            {"environment": environment, "owner_id": owner_id, "day": day, "limit": catalog.daily_generation},
        ).first()
        budget = conn.execute(
            text(
                """
                UPDATE app.run_budgets
                SET art_used = art_used + 1
                WHERE environment = :environment AND root_run_id = :root_run_id AND art_used < art_limit
                RETURNING art_used
                """
            ),  # 聊天任务的生图上限是 0，所以这里加不上
            {"environment": environment, "root_run_id": root_run_id},
        ).first()
    else:
        daily = conn.execute(
            text(
                """
                UPDATE app.daily_usage
                SET generation_used = generation_used + 1
                WHERE environment = :environment AND owner_id = :owner_id AND day = :day
                  AND generation_used < :limit
                RETURNING generation_used
                """
            ),  # 短对话、规划和看图共用每日生成次数
            {"environment": environment, "owner_id": owner_id, "day": day, "limit": catalog.daily_generation},
        ).first()
        budget = conn.execute(
            text(
                """
                UPDATE app.run_budgets
                SET text_used = text_used + 1
                WHERE environment = :environment AND root_run_id = :root_run_id AND text_used < text_limit
                RETURNING text_used
                """
            ),  # 根任务的文本列
            {"environment": environment, "root_run_id": root_run_id},
        ).first()
    if daily is None or budget is None:
        raise Denied()  # 两列必须都加成功。事务回滚，两边都不会留下这次加一


def _insert_ledger(conn, environment, owner_id, root_run_id, operation_id, operation, model, attempt_id, attempt_no) -> None:
    """作用：插入一行尚未结算的账本，成本为空。
    输入：conn 为事务；其后参数定位这次尝试并写入操作名、模型名和尝试号。
    输出：无。
    """
    conn.execute(
        text(
            """
            INSERT INTO app.usage_ledger (
              environment, attempt_id, root_run_id, owner_id, operation_id, operation, model, status, attempt_no, cost_cny
            ) VALUES (
              :environment, :attempt_id, :root_run_id, :owner_id, :operation_id, :operation, :model, 'held', :attempt_no, NULL
            )
            """
        ),  # status 先是 held，发送结束后再改
        {
            "environment": environment,
            "attempt_id": attempt_id,
            "root_run_id": root_run_id,
            "owner_id": owner_id,
            "operation_id": operation_id,
            "operation": operation,
            "model": model,
            "attempt_no": attempt_no,
        },
    )


def _ids(environment: str, owner_id: uuid.UUID, operation_id: str, root_run_id: uuid.UUID) -> dict:
    """作用：收成预留表常用的四个定位字段。
    输入：environment、owner_id、operation_id、root_run_id。
    输出：供 SQL 绑定的字典。
    """
    return {"environment": environment, "owner_id": owner_id, "operation_id": operation_id, "root_run_id": root_run_id}


def _lease_alive(redis, key: str) -> bool:
    """作用：判断租约是否还在。读失败当成不在。
    输入：redis 为客户端；key 为租约键。
    输出：还在为 True，否则 False。
    """
    try:
        return bool(redis.exists(key))  # 1 表示还在 45 秒窗口里
    except RedisError:
        return False  # 读不到就不当成还活着


def _release(redis, key: str) -> None:
    """作用：删除租约。Redis 不可用时忽略。
    输入：redis 为客户端；key 为租约键。
    输出：无。
    """
    try:
        redis.delete(key)  # 终态之后，同一操作号的重放不再需要这把锁
    except RedisError:
        return  # 删除失败不改变已经提交的账本
