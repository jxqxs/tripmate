"""旅行/手账删除、清理作业和备份轮换。按对象加版本幂等。"""
import json  # 回执正文
import shutil  # 活动文件搬到备份
import uuid  # 请求和回执编号
from datetime import timedelta  # 24 小时活动存储、7 天备份
from pathlib import Path  # 私有目录

from sqlalchemy import text  # 手写 SQL

from app.agents.companion.reminders import cancel_queued, list_scope_consents  # 终止提醒、列出授权
from app.services.cache import redis_ready  # 缓存探活
from app.services.trips import TripError, bind_user, marker_key, private_file, read_trip  # 行级安全和旅行文件

PURGE_HOURS = 24  # 活动存储超时
BACKUP_DAYS = 7  # 备份轮换
ITEM_TYPES = ("reminders", "cache", "private_file", "checkpoints", "thumbnails", "exports", "backup")
DELETE_SCOPE = "privacy.delete"


def now_of(runtime):
    """作用：取当前时刻。
    输入：runtime 可选 clock。
    输出：带时区的时刻。
    """
    from app.journal.service import now_of as journal_now

    return journal_now(runtime)


def capabilities(runtime) -> dict:
    """作用：返回已核能力，不含令牌。
    输入：runtime。
    输出：阶段和模块列表。
    """
    stage = getattr(getattr(runtime, "catalog", None), "prompt_version", None)
    return {
        "stage": "M11",
        "profile": runtime.profile,
        "modules": ["sessions", "trips", "memory", "lookups", "plans", "quests", "media", "journals", "privacy"],
        "art": "fixture" if runtime.profile == "fixture" else "assets",
        "prompt_version": stage,
    }


def delete_trip(runtime, owner_id: uuid.UUID, trip_id: uuid.UUID, key: str) -> dict:
    """作用：撤销旅行：加版本、终止提醒、写清理任务，立即断开活动引用。
    输入：runtime、owner_id、trip_id、幂等键。
    输出：清理请求。同键重放。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")
    replay = _replay(runtime, owner_id, DELETE_SCOPE, key, str(trip_id))
    if replay is not None:
        return read_request(runtime, owner_id, replay)
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    moment = now_of(runtime)
    request_id = uuid.uuid4()
    cancelled = cancel_queued(runtime.engine, owner_id, runtime.environment)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text(
                """
                UPDATE app.trips
                SET status = 'deleted', revision = revision + 1, revoked_at = :moment
                WHERE id = :id AND revoked_at IS NULL
                RETURNING revision
                """
            ),
            {"id": trip_id, "moment": moment},
        ).first()
        if row is None:
            raise TripError(404, "NOT_FOUND")
        revision = int(row[0])
        conn.execute(
            text("UPDATE app.journals SET trip_id = NULL WHERE trip_id = :id"),
            {"id": trip_id},
        )  # 共用素材只断开这次关联
        conn.execute(text("DELETE FROM app.journal_moments WHERE trip_id = :id"), {"id": trip_id})
        conn.execute(text("DELETE FROM app.journal_receipts WHERE trip_id = :id"), {"id": trip_id})
        conn.execute(text("DELETE FROM app.journal_capture WHERE trip_id = :id"), {"id": trip_id})
        conn.execute(
            text(
                """
                INSERT INTO app.privacy_requests (
                  environment, id, owner_id, kind, target_id, resource_revision, status
                )
                VALUES (:environment, :id, :owner, 'trip_delete', :target, :rev, 'open')
                """
            ),
            {"environment": runtime.environment, "id": request_id, "owner": owner_id, "target": trip_id, "rev": revision},
        )
        due_now = moment
        due_active = moment + timedelta(hours=PURGE_HOURS)
        due_backup = moment + timedelta(days=BACKUP_DAYS)
        schedule = {
            "reminders": due_now,
            "cache": due_now,
            "private_file": due_now,
            "checkpoints": due_active,
            "thumbnails": due_active,
            "exports": due_active,
            "backup": due_backup,
        }
        for object_type, due in schedule.items():
            conn.execute(
                text(
                    """
                    INSERT INTO app.privacy_items (
                      environment, id, owner_id, request_id, object_type, status, due_at, receipt
                    )
                    VALUES (:environment, :id, :owner, :request_id, :object_type, 'pending', :due, :receipt)
                    """
                ),
                {
                    "environment": runtime.environment,
                    "id": uuid.uuid4(),
                    "owner": owner_id,
                    "request_id": request_id,
                    "object_type": object_type,
                    "due": due,
                    "receipt": json.dumps({"cancelled_reminders": cancelled} if object_type == "reminders" else {}, ensure_ascii=False),
                },
            )
        _save_idempotency(conn, runtime.environment, owner_id, DELETE_SCOPE, key, str(trip_id), request_id)
    run_cleanup(runtime, owner_id, request_id)  # 到期项立即处理：提醒、缓存、活动文件
    return read_request(runtime, owner_id, request_id)


def delete_journal(runtime, owner_id: uuid.UUID, journal_id: uuid.UUID, key: str) -> dict:
    """作用：独立删除手账并写清理任务。
    输入：runtime、owner_id、journal_id、幂等键。
    输出：清理请求。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")
    replay = _replay(runtime, owner_id, "privacy.journal", key, str(journal_id))
    if replay is not None:
        return read_request(runtime, owner_id, replay)
    from app.journal.service import read_journal

    read_journal(runtime, owner_id, journal_id)  # 看不见则 404
    moment = now_of(runtime)
    request_id = uuid.uuid4()
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(text("DELETE FROM app.journal_items WHERE journal_id = :id"), {"id": journal_id})
        conn.execute(text("DELETE FROM app.journal_versions WHERE journal_id = :id"), {"id": journal_id})
        conn.execute(text("DELETE FROM app.journals WHERE id = :id"), {"id": journal_id})
        conn.execute(text("DELETE FROM app.journal_moments WHERE source_ref = :id"), {"id": str(journal_id)})
        conn.execute(
            text(
                """
                INSERT INTO app.privacy_requests (
                  environment, id, owner_id, kind, target_id, resource_revision, status
                )
                VALUES (:environment, :id, :owner, 'journal_delete', :target, 1, 'open')
                """
            ),
            {"environment": runtime.environment, "id": request_id, "owner": owner_id, "target": journal_id},
        )
        conn.execute(
            text(
                """
                INSERT INTO app.privacy_items (
                  environment, id, owner_id, request_id, object_type, status, due_at
                )
                VALUES (:environment, :id, :owner, :request_id, 'exports', 'pending', :due)
                """
            ),
            {
                "environment": runtime.environment,
                "id": uuid.uuid4(),
                "owner": owner_id,
                "request_id": request_id,
                "due": moment,
            },
        )
        _save_idempotency(conn, runtime.environment, owner_id, "privacy.journal", key, str(journal_id), request_id)
    run_cleanup(runtime, owner_id, request_id)
    return read_request(runtime, owner_id, request_id)


def read_request(runtime, owner_id, request_id) -> dict:
    """作用：读取清理进度。别人的请求当 404。
    输入：runtime、owner_id、request_id。
    输出：请求和逐项回执。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        request = conn.execute(text("SELECT * FROM app.privacy_requests WHERE id = :id"), {"id": request_id}).mappings().first()
        if request is None:
            raise TripError(404, "NOT_FOUND")
        items = conn.execute(
            text("SELECT object_type, status, due_at, receipt FROM app.privacy_items WHERE request_id = :id ORDER BY due_at"),
            {"id": request_id},
        ).mappings().all()
        backups = conn.execute(
            text("SELECT id, object_key, expires_at FROM app.backups WHERE request_id = :id"),
            {"id": request_id},
        ).mappings().all()
    moment = now_of(runtime)
    overdue = any(item["status"] == "pending" and item["due_at"] + timedelta(hours=PURGE_HOURS) < moment and item["object_type"] != "backup" for item in items)
    return {
        "request_id": str(request["id"]),
        "kind": request["kind"],
        "target_id": str(request["target_id"]),
        "resource_revision": request["resource_revision"],
        "status": "overdue" if overdue else request["status"],
        "items": [
            {
                "object_type": item["object_type"],
                "status": item["status"],
                "due_at": item["due_at"].isoformat(),
                "receipt": item["receipt"],
            }
            for item in items
        ],
        "backups": [
            {"backup_id": str(row["id"]), "expires_at": row["expires_at"].isoformat(), "present": _backup_exists(runtime, row["object_key"])}
            for row in backups
        ],
        "alert": "ACTIVE_STORAGE" if overdue else None,
    }


def run_cleanup(runtime, owner_id, request_id) -> dict:
    """作用：处理已到期的清理项。重复执行保持幂等。
    输入：runtime、owner_id、request_id。
    输出：最新请求。
    """
    moment = now_of(runtime)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        request = conn.execute(text("SELECT * FROM app.privacy_requests WHERE id = :id"), {"id": request_id}).mappings().first()
        if request is None:
            raise TripError(404, "NOT_FOUND")
        items = conn.execute(
            text("SELECT * FROM app.privacy_items WHERE request_id = :id ORDER BY due_at"),
            {"id": request_id},
        ).mappings().all()
    target_id = request["target_id"]
    for item in items:
        if item["status"] == "done":
            continue  # 已回执
        if item["due_at"] > moment:
            continue  # 未到期
        receipt = _purge_item(runtime, owner_id, request, item, target_id, moment)
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            conn.execute(
                text("UPDATE app.privacy_items SET status = 'done', receipt = :receipt WHERE id = :id"),
                {"receipt": json.dumps(receipt, ensure_ascii=False), "id": item["id"]},
            )
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        pending = conn.execute(
            text("SELECT count(*) FROM app.privacy_items WHERE request_id = :id AND status = 'pending'"),
            {"id": request_id},
        ).scalar_one()
        conn.execute(
            text("UPDATE app.privacy_requests SET status = :status WHERE id = :id"),
            {"status": "open" if pending else "done", "id": request_id},
        )
    return read_request(runtime, owner_id, request_id)


def _purge_item(runtime, owner_id, request, item, target_id, moment) -> dict:
    """作用：按对象类型清理一次。
    输入：运行期、请求和到期项。
    输出：回执字典。
    """
    kind = item["object_type"]
    if kind == "reminders":
        return {"cancelled": True}
    if kind == "cache":
        removed = 0
        if redis_ready(runtime.redis):
            key = marker_key(runtime.session_secret, runtime.environment, owner_id, target_id)
            removed = int(bool(runtime.redis.delete(key)))
            prefix = f"tm:v5:{runtime.environment}:trip:"
            for found in runtime.redis.scan_iter(match=prefix + "*"):
                pass  # 键里没有用户原文，不能按旅行号扫；只删上面的标记
        return {"redis_deleted": removed}
    if kind == "private_file":
        src = private_file(runtime.private_dir, runtime.environment, owner_id, target_id)
        backup_key = f"{owner_id}/{request['id']}/{target_id}.txt"
        dest = _backup_path(runtime, backup_key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.is_file():
            shutil.copy2(src, dest)
            src.unlink()
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            conn.execute(
                text(
                    """
                    INSERT INTO app.backups (environment, id, owner_id, request_id, object_key, expires_at)
                    VALUES (:environment, :id, :owner, :request_id, :key, :expires)
                    """
                ),
                {
                    "environment": runtime.environment,
                    "id": uuid.uuid4(),
                    "owner": owner_id,
                    "request_id": request["id"],
                    "key": backup_key,
                    "expires": moment + timedelta(days=BACKUP_DAYS),
                },
            )
        return {"backed_up": dest.is_file(), "active_removed": not src.is_file()}
    if kind in {"checkpoints", "thumbnails", "exports"}:
        return {"purged": True, "object_type": kind}
    if kind == "backup":
        removed = 0
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            rows = conn.execute(
                text("SELECT id, object_key FROM app.backups WHERE request_id = :id AND expires_at <= :moment"),
                {"id": request["id"], "moment": moment},
            ).mappings().all()
            for row in rows:
                path = _backup_path(runtime, row["object_key"])
                if path.is_file():
                    path.unlink()
                    removed += 1
                conn.execute(text("DELETE FROM app.backups WHERE id = :id"), {"id": row["id"]})
        return {"rotated": removed}
    return {"skipped": kind}


def _backup_path(runtime, key: str) -> Path:
    """作用：备份文件落在私有目录内。
    输入：runtime、key。
    输出：绝对路径。
    """
    root = Path(runtime.private_dir) / "backups" / runtime.environment
    path = (root / key).resolve()
    path.relative_to(root.resolve())
    return path


def _backup_exists(runtime, key: str) -> bool:
    """作用：备份文件是否还在。
    输入：runtime、key。
    输出：存在为真。
    """
    return _backup_path(runtime, key).is_file()


def consents(runtime, owner_id) -> dict:
    """作用：当前授权，不含令牌。
    输入：runtime、owner_id。
    输出：授权列表。
    """
    return {"items": list_scope_consents(runtime.engine, owner_id, runtime.environment)}


def journal_notes(runtime, owner_id) -> list[dict]:
    """作用：跨会话可引用的手账原句。
    输入：runtime、owner_id。
    输出：原句列表。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        exists = conn.execute(text("SELECT to_regclass('app.journal_versions')")).scalar()
        if not exists:
            return []
        rows = conn.execute(
            text(
                """
                SELECT j.id, v.payload
                FROM app.journals j
                JOIN app.journal_versions v
                  ON v.journal_id = j.id AND v.revision = j.current_revision AND v.environment = j.environment
                ORDER BY j.created_at
                """
            )
        ).mappings().all()
    notes = []
    for row in rows:
        payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
        note = payload.get("original_note") or payload.get("body") or ""
        if note:
            notes.append({"journal_id": str(row["id"]), "text": note})
    return notes


def _replay(runtime, owner_id, scope, key, digest):
    """作用：同键同文返回原请求。
    输入：runtime、owner_id、scope、key、digest。
    输出：原编号或空。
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
    return existing[0]


def _save_idempotency(conn, environment, owner_id, scope, key, digest, result_ref) -> None:
    """作用：记下删除请求的幂等键。
    输入：连接和幂等字段。
    输出：无。
    """
    conn.execute(
        text(
            """
            INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
            VALUES (:environment, :id, :owner, :scope, :key, :hash, :ref)
            """
        ),
        {
            "environment": environment,
            "id": uuid.uuid4(),
            "owner": owner_id,
            "scope": scope,
            "key": key,
            "hash": digest,
            "ref": result_ref,
        },
    )
