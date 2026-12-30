"""站内提醒。发送前重新检查同意、静默、冷却和当日次数。

浏览器是否在线不影响这里的判断：到点仍不该发的提醒继续留在队列里。
"""
import uuid  # 每条提醒用服务端生成的编号，客户端不能指定
from datetime import datetime, time, timedelta  # 静默用钟点，冷却用时间差

from sqlalchemy import text  # 手写 SQL，便于把行锁和条件更新放在同一条语句里

from app.services.trips import bind_user  # 事务内设置当前用户，行级安全才看得到自己的行

QUIET_START = time(22, 0)  # 22:00 起进入静默，含 22:00 整
QUIET_END = time(8, 0)  # 次日 08:00 起可以发送，08:00 整不再静默
COOLDOWN = timedelta(minutes=180)  # 两条已发送提醒至少相隔 180 分钟
DAILY_CAP = 2  # 按 Asia/Shanghai 的日期，每个账号每天最多发出 2 条
NOTICE = "要不要看一眼接下来的安排？"  # 固定文案。提醒里不放用户原话，也不放价格


def in_quiet(moment: datetime) -> bool:
    """作用：判断时刻是否落在 22:00 到次日 08:00。
    输入：moment 为带时区的时刻。
    输出：在静默内为 True。
    """
    clock = moment.timetz().replace(tzinfo=None)  # 只留钟点，避免时区对象和 time 不能比较
    return clock >= QUIET_START or clock < QUIET_END  # 21:59 为假，22:00 和 07:59 为真，08:00 为假


def set_consent(engine, owner_id: uuid.UUID, environment: str, enabled: bool) -> dict:
    """作用：打开或关闭主动提醒，并把修订号加一。
    输入：engine 为数据库；owner_id、environment 定位用户；enabled 为是否允许。
    输出：含 enabled 和 revision 的字典。
    """
    with engine.begin() as conn:  # 提交才算授权变更完成
        bind_user(conn, owner_id, environment)  # 行级安全要求先声明自己是谁
        row = conn.execute(
            text(
                """
                INSERT INTO app.consents (environment, owner_id, scope, enabled)
                VALUES (:environment, :owner_id, 'proactive', :enabled)
                ON CONFLICT (environment, owner_id, scope)
                DO UPDATE SET enabled = EXCLUDED.enabled, revision = app.consents.revision + 1, updated_at = now()
                RETURNING enabled, revision
                """
            ),
            # scope 固定为 proactive。旅行工具、看图等其他授权不在这张接口里改
            {"environment": environment, "owner_id": owner_id, "enabled": enabled},
        ).one()  # 插入或更新都必须返回当前开关和修订号
    return {"scope": "proactive", "enabled": row.enabled, "revision": row.revision}


ALLOWED_SCOPES = {"proactive", "cloud_image", "location", "private_index"}  # 各项独立授权


def set_scope_consent(engine, owner_id: uuid.UUID, environment: str, scope: str, enabled: bool) -> dict:
    """作用：打开或关闭一项独立授权。
    输入：engine、owner_id、environment、scope、enabled。
    输出：含 scope、enabled、revision 的字典。
    """
    if scope not in ALLOWED_SCOPES:
        from app.services.trips import TripError  # 延迟导入避免循环

        raise TripError(422, "INVALID_INPUT")  # 不接受任意 scope
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        row = conn.execute(
            text(
                """
                INSERT INTO app.consents (environment, owner_id, scope, enabled)
                VALUES (:environment, :owner_id, :scope, :enabled)
                ON CONFLICT (environment, owner_id, scope)
                DO UPDATE SET enabled = EXCLUDED.enabled, revision = app.consents.revision + 1, updated_at = now()
                RETURNING enabled, revision
                """
            ),
            {"environment": environment, "owner_id": owner_id, "scope": scope, "enabled": enabled},
        ).one()
    return {"scope": scope, "enabled": row.enabled, "revision": row.revision}


def read_scope_consent(engine, owner_id: uuid.UUID, environment: str, scope: str) -> dict:
    """作用：读取一项授权。没有记录视为关闭。
    输入：engine、owner_id、environment、scope。
    输出：enabled 和 revision。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        row = conn.execute(
            text("SELECT enabled, revision FROM app.consents WHERE scope = :scope"),
            {"scope": scope},
        ).first()
    if row is None:
        return {"scope": scope, "enabled": False, "revision": 0}  # 默认关闭
    return {"scope": scope, "enabled": bool(row.enabled), "revision": int(row.revision)}


def cancel_queued(engine, owner_id: uuid.UUID, environment: str) -> list[str]:
    """作用：终止尚未发出的提醒，删除旅行时调用。
    输入：engine、owner_id、environment。
    输出：被取消的提醒编号。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        rows = conn.execute(
            text(
                """
                UPDATE app.reminders SET status = 'cancelled'
                WHERE status = 'queued'
                RETURNING id
                """
            )
        ).scalars().all()
    return [str(item) for item in rows]


def list_scope_consents(engine, owner_id: uuid.UUID, environment: str) -> list[dict]:
    """作用：列出当前账号的独立授权，不含令牌。
    输入：engine、owner_id、environment。
    输出：授权列表。
    """
    items = []
    for scope in ALLOWED_SCOPES:
        items.append(read_scope_consent(engine, owner_id, environment, scope))
    return items


def schedule_reminder(engine, owner_id: uuid.UUID, environment: str, due_at: datetime) -> dict:
    """作用：登记一条待发送提醒。登记时不判断静默。
    输入：engine、owner_id、environment 定位用户；due_at 为到期时刻。
    输出：含 reminder_id 和 status 的字典。
    """
    reminder_id = uuid.uuid4()  # 编号在写库前生成，返回值不依赖数据库回传
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)  # 只能给当前登录用户排队
        conn.execute(
            text(
                """
                INSERT INTO app.reminders (environment, id, owner_id, due_at, status)
                VALUES (:environment, :id, :owner_id, :due_at, 'queued')
                """
            ),
            # status 从 queued 开始。sent / suppressed 只能由领取逻辑改写
            {"environment": environment, "id": reminder_id, "owner_id": owner_id, "due_at": due_at},
        )
    return {"reminder_id": str(reminder_id), "status": "queued"}


def dispatch_due(engine, owner_id: uuid.UUID, environment: str, moment: datetime) -> dict:
    """作用：领取当前用户已经到期的提醒。静默、超限或冷却未到时保持排队。
    输入：engine、owner_id、environment 定位用户；moment 为当前时刻。
    输出：含 sent、held、suppressed 的字典。
    """
    with engine.begin() as conn:  # 检查和改状态放在同一个事务，避免查完又被别人领走
        bind_user(conn, owner_id, environment)
        allowed = conn.execute(
            text(
                """
                SELECT enabled FROM app.consents
                WHERE environment = :environment AND owner_id = :owner_id AND scope = 'proactive'
                """
            ),
            {"environment": environment, "owner_id": owner_id},
        ).scalar()  # 没有记录时是 None，和 false 一样按未授权处理
        due = conn.execute(
            text(
                """
                SELECT id FROM app.reminders
                WHERE environment = :environment AND owner_id = :owner_id
                  AND status = 'queued' AND due_at <= :moment
                ORDER BY due_at
                FOR UPDATE SKIP LOCKED
                """
            ),
            # SKIP LOCKED：另一条领取已经锁住的行直接跳过，不在这里排队等待
            {"environment": environment, "owner_id": owner_id, "moment": moment},
        ).scalars().all()
        if not allowed:
            # 授权已撤销。到期项标记为 suppressed，后面即使重新打开，也不补发这批旧提醒
            if due:
                conn.execute(
                    text(
                        """
                        UPDATE app.reminders SET status = 'suppressed'
                        WHERE environment = :environment AND owner_id = :owner_id AND id = ANY(:ids)
                        """
                    ),
                    {"environment": environment, "owner_id": owner_id, "ids": due},
                )
            return {"sent": [], "held": [], "suppressed": [str(item) for item in due]}
        if in_quiet(moment) or not due:
            # 静默时段什么都不改。到期项继续 queued，等 08:00 之后的领取再决定
            return {"sent": [], "held": [str(item) for item in due], "suppressed": []}
        sent_today = conn.execute(
            text(
                """
                SELECT count(*) FROM app.reminders
                WHERE environment = :environment AND owner_id = :owner_id AND status = 'sent'
                  AND (sent_at AT TIME ZONE 'Asia/Shanghai')::date = (:moment AT TIME ZONE 'Asia/Shanghai')::date
                """
            ),
            # 按上海日期计数。21:59 和次日 08:00 分属两天，不会互相占用名额
            {"environment": environment, "owner_id": owner_id, "moment": moment},
        ).scalar_one()
        last_sent = conn.execute(
            text(
                """
                SELECT max(sent_at) FROM app.reminders
                WHERE environment = :environment AND owner_id = :owner_id AND status = 'sent'
                """
            ),
            {"environment": environment, "owner_id": owner_id},
        ).scalar()  # 还没发过时是 None，冷却条件不成立
        if sent_today >= DAILY_CAP or (last_sent is not None and moment - last_sent < COOLDOWN):
            # 当天已满或距离上次不足 180 分钟。留在队列，不改成失败，避免用户看到一条发不出去的通知
            return {"sent": [], "held": [str(item) for item in due], "suppressed": []}
        chosen = due[0]  # 到期项已按时间排序，每次只发最早的一条
        conn.execute(
            text(
                """
                UPDATE app.reminders SET status = 'sent', sent_at = :moment
                WHERE environment = :environment AND id = :id
                """
            ),
            # sent_at 用调用方传入的时刻。测试可以把时钟固定在 21:59 或 08:00
            {"environment": environment, "id": chosen, "moment": moment},
        )
        held = [str(item) for item in due[1:]]  # 同一次领取里其余到期项留到下一次
        return {"sent": [{"id": str(chosen), "text": NOTICE}], "held": held, "suppressed": []}
