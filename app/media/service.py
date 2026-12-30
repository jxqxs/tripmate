"""上传、分组、事件、看图排队和预览清理。"""
import json  # jsonb 字段
import uuid  # 素材和作业编号
from datetime import datetime, timedelta  # 预览 24 小时
from pathlib import Path  # 私有原件
from zoneinfo import ZoneInfo  # 与其他模块同一时区

from sqlalchemy import text  # 手写 SQL

from app.agents.companion.reminders import read_scope_consent  # 看图和定位独立授权
from app.media.images import hamming, inspect, make_preview, near_duplicate, preview_has_gps  # 校验和折叠
from app.services.trips import TripError, bind_user  # 行级安全和错误

ZONE = ZoneInfo("Asia/Shanghai")
NEAR_WINDOW = timedelta(seconds=120)  # 近重复时间窗
PREVIEW_TTL = timedelta(hours=24)  # 派生预览 24 小时
BATCH_MIB = 100  # 每批总量
MAX_FILES = 20  # 每批张数
ANALYZE_MAX = 8  # 看图最多 8 张
ANALYZE_BATCH = 2  # 每批 2 张


def now_of(runtime) -> datetime:
    """作用：取当前时刻。
    输入：runtime 可选 clock。
    输出：带时区的时刻。
    """
    clock = getattr(runtime, "clock", None)
    if clock is not None:
        return clock()
    return datetime.now(ZONE)


def upload_batch(runtime, owner_id: uuid.UUID, files: list[dict], trip_id=None) -> dict:
    """作用：逐张校验并分组。单张失败不影响其他已通过的素材。
    输入：runtime、owner_id、files 为 {filename, mime, data, captured_at} 列表、trip_id 可空。
    输出：含 items 和 groups 的字典。
    """
    if len(files) > MAX_FILES:
        raise TripError(422, "TOO_MANY_FILES")
    total = sum(len(item.get("data") or b"") for item in files)
    if total > BATCH_MIB * 1024 * 1024:
        raise TripError(422, "BATCH_TOO_LARGE")
    location_on = read_scope_consent(runtime.engine, owner_id, runtime.environment, "location")["enabled"]
    moment = now_of(runtime)
    items = []  # 每张结果
    for index, incoming in enumerate(files):
        try:
            items.append(_save_one(runtime, owner_id, trip_id, incoming, location_on, moment, index))
        except TripError as exc:
            items.append({"status": "rejected", "index": index, "filename": incoming.get("filename"), "code": exc.code})
    groups = _groups_view(items)
    return {"items": items, "groups": groups, "plan_writes": 0, "network": False}


def _save_one(runtime, owner_id, trip_id, incoming, location_on, moment, index) -> dict:
    """作用：保存一张通过校验的图。
    输入：运行期、归属、文件和定位开关。
    输出：对外素材字典。
    """
    data = incoming["data"]
    info = inspect(data, incoming.get("mime"))
    captured = incoming.get("captured_at") or info["captured_at"]
    tz_known = bool(incoming.get("timezone_known") or info["timezone_known"])
    gps = info["gps"] if location_on else None  # 无定位授权不保存坐标
    media_id = uuid.uuid4()
    existing = _find_sha(runtime, owner_id, info["sha256"])
    if existing is not None:
        object_key = existing["object_key"]  # 复用原件
        preview_key = existing.get("preview_key")
        preview_expires = existing.get("preview_expires_at")
        group_id = existing["group_id"]
        role = "exact"
        exact_of = existing["id"]
        ham = 0
        rgb = info["image"]
        preview = None
    else:
        object_key = f"{owner_id}/{media_id}.bin"
        _write_bytes(runtime, object_key, data)
        rgb = info["image"]
        preview = make_preview(rgb)
        preview_key = f"{owner_id}/{media_id}.preview.jpg"
        _write_bytes(runtime, preview_key, preview)
        preview_expires = moment + PREVIEW_TTL
        match = _find_near(runtime, owner_id, info["phash"], captured)
        if match is not None:
            group_id = match["group_id"]
            role = "near"
            exact_of = None
            ham = match["hamming"]
        else:
            group_id = uuid.uuid4()
            role = "representative"
            exact_of = None
            ham = None
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text(
                """
                INSERT INTO app.media (
                  environment, id, owner_id, trip_id, sha256, phash, mime, byte_len, width, height,
                  captured_at, timezone_known, has_gps, gps, object_key, preview_key, preview_expires_at,
                  group_id, role, exact_of, hamming
                )
                VALUES (
                  :environment, :id, :owner, :trip_id, :sha256, :phash, :mime, :byte_len, :width, :height,
                  :captured_at, :tz, :has_gps, :gps, :object_key, :preview_key, :preview_expires,
                  :group_id, :role, :exact_of, :hamming
                )
                """
            ),
            {
                "environment": runtime.environment,
                "id": media_id,
                "owner": owner_id,
                "trip_id": None if not trip_id else uuid.UUID(str(trip_id)),
                "sha256": info["sha256"],
                "phash": info["phash"],
                "mime": info["mime"],
                "byte_len": info["byte_len"],
                "width": info["width"],
                "height": info["height"],
                "captured_at": captured,
                "tz": tz_known,
                "has_gps": info["has_gps"],
                "gps": json.dumps(gps) if gps else None,
                "object_key": object_key,
                "preview_key": preview_key,
                "preview_expires": preview_expires,
                "group_id": group_id,
                "role": role,
                "exact_of": exact_of,
                "hamming": ham,
            },
        )
    preview_bytes = preview if existing is None else _read_bytes(runtime, preview_key) if preview_key else b""
    return {
        "status": "ok",
        "index": index,
        "media_id": str(media_id),
        "sha256": info["sha256"],
        "phash": info["phash"],
        "mime": info["mime"],
        "fold": None if role == "representative" else role,
        "expandable": role == "near",
        "group_id": str(group_id),
        "role": role,
        "duplicate_of": None if exact_of is None else str(exact_of),
        "hamming": ham,
        "original_available": True,
        "has_gps": info["has_gps"],
        "gps_in_preview": bool(preview_bytes) and preview_has_gps(preview_bytes),
        "captured_at": captured.isoformat() if captured else None,
        "timezone_known": tz_known,
    }


def _find_sha(runtime, owner_id, digest) -> dict | None:
    """作用：查找同一账号已有的精确重复。
    输入：runtime、owner_id、digest。
    输出：代表行或空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text(
                """
                SELECT id, object_key, preview_key, preview_expires_at, group_id
                FROM app.media
                WHERE sha256 = :sha AND revoked_at IS NULL
                ORDER BY created_at
                LIMIT 1
                """
            ),
            {"sha": digest},
        ).mappings().first()
    return dict(row) if row else None


def _find_near(runtime, owner_id, phash_hex, captured) -> dict | None:
    """作用：在 120 秒内按组代表比较感知哈希。时间未知只做精确合并。
    输入：runtime、owner_id、phash_hex、captured。
    输出：命中时含 group_id 和 hamming。
    """
    if captured is None:
        return None  # 时间未知不自动近重复
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                """
                SELECT id, group_id, phash, captured_at
                FROM app.media
                WHERE revoked_at IS NULL AND role = 'representative' AND captured_at IS NOT NULL
                """
            )
        ).mappings().all()
    best = None
    for row in rows:
        other = row["captured_at"]
        if other.tzinfo is None:
            other = other.replace(tzinfo=ZONE)
        if abs((captured - other).total_seconds()) > NEAR_WINDOW.total_seconds():
            continue
        dist = hamming(phash_hex, row["phash"])
        if near_duplicate(dist) and (best is None or dist < best["hamming"]):
            best = {"group_id": row["group_id"], "hamming": dist, "id": row["id"]}
    return best


def _groups_view(items: list[dict]) -> list[dict]:
    """作用：按组汇总折叠结果。
    输入：items 为本批通过或失败的条目。
    输出：组列表。
    """
    buckets = {}
    for item in items:
        if item.get("status") != "ok":
            continue
        gid = item["group_id"]
        buckets.setdefault(gid, {"group_id": gid, "representative": None, "exact": [], "near": [], "expandable": False})
        if item["role"] == "representative":
            buckets[gid]["representative"] = item["media_id"]
        elif item["role"] == "exact":
            buckets[gid]["exact"].append(item["media_id"])
        elif item["role"] == "near":
            buckets[gid]["near"].append(item["media_id"])
            buckets[gid]["expandable"] = True
    return list(buckets.values())


def original_path(runtime, owner_id, media_id) -> Path:
    """作用：取出原件的私有路径。
    输入：runtime、owner_id、media_id。
    输出：文件路径。看不见时抛出 404。
    """
    row = _get_media(runtime, owner_id, media_id)
    path = _abs(runtime, row["object_key"])
    if not path.is_file():
        raise TripError(404, "NOT_FOUND")
    return path


def preview_bytes(runtime, owner_id, media_id) -> bytes:
    """作用：读取仍有效的去定位预览。
    输入：runtime、owner_id、media_id。
    输出：预览字节。过期或不存在为 404。
    """
    row = _get_media(runtime, owner_id, media_id)
    if not row["preview_key"]:
        raise TripError(404, "NOT_FOUND")
    expires = row["preview_expires_at"]
    if expires is not None and now_of(runtime) >= expires:
        raise TripError(404, "PREVIEW_EXPIRED")
    data = _read_bytes(runtime, row["preview_key"])
    if data is None:
        raise TripError(404, "NOT_FOUND")
    return data


def delete_media(runtime, owner_id, media_id) -> dict:
    """作用：删除素材记录并保留原件直到用户删除文件。
    输入：runtime、owner_id、media_id。
    输出：已删除状态。
    """
    row = _get_media(runtime, owner_id, media_id)
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(text("UPDATE app.media SET revoked_at = now() WHERE id = :id"), {"id": media_id})
    for key in (row["object_key"], row["preview_key"]):
        if key:
            path = _abs(runtime, key)
            if path.is_file():
                path.unlink()  # 用户主动删除才去原件
    return {"media_id": str(media_id), "status": "deleted"}


def purge_previews(runtime, owner_id=None) -> dict:
    """作用：清掉过期预览，原件保留。
    输入：runtime；owner_id 可空表示当前实现按调用方用户。
    输出：清理数量。
    """
    moment = now_of(runtime)
    with runtime.engine.begin() as conn:
        if owner_id is not None:
            bind_user(conn, owner_id, runtime.environment)
            rows = conn.execute(
                text(
                    """
                    SELECT id, preview_key FROM app.media
                    WHERE preview_key IS NOT NULL AND preview_expires_at IS NOT NULL AND preview_expires_at <= :moment
                    """
                ),
                {"moment": moment},
            ).mappings().all()
        else:
            rows = []
        removed = 0
        for row in rows:
            path = _abs(runtime, row["preview_key"])
            if path.is_file():
                path.unlink()
            conn.execute(
                text("UPDATE app.media SET preview_key = NULL, preview_expires_at = NULL WHERE id = :id"),
                {"id": row["id"]},
            )
            removed += 1
    return {"removed": removed}


def create_event(runtime, owner_id, body: dict) -> dict:
    """作用：建立候选事件。未确认不写入到访。
    输入：runtime、owner_id、body。
    输出：事件字典。
    """
    event_id = uuid.uuid4()
    media_id = body.get("media_id")
    place = str(body.get("place_text") or "")
    confirmed = bool(body.get("confirmed"))
    if confirmed and not place:
        raise TripError(422, "INVALID_INPUT")  # 不能无地点确认到访
    kind = "visited" if confirmed else "candidate"
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        gps_place = None
        tz_known = bool(body.get("timezone_known"))
        if media_id:
            media = conn.execute(text("SELECT gps, timezone_known FROM app.media WHERE id = :id"), {"id": media_id}).mappings().first()
            if media is None:
                raise TripError(404, "NOT_FOUND")
            tz_known = tz_known or bool(media["timezone_known"])
            if media["gps"]:
                gps_place = "gps"
        needs = True
        if confirmed and place:
            needs = False
        conn.execute(
            text(
                """
                INSERT INTO app.life_events (
                  environment, id, owner_id, trip_id, media_id, kind, confirmed, place_text,
                  possible_place, occurred_at, timezone_known, needs_confirmation
                )
                VALUES (
                  :environment, :id, :owner, :trip_id, :media_id, :kind, :confirmed, :place,
                  :possible, :occurred, :tz, :needs
                )
                """
            ),
            {
                "environment": runtime.environment,
                "id": event_id,
                "owner": owner_id,
                "trip_id": None if not body.get("trip_id") else uuid.UUID(str(body["trip_id"])),
                "media_id": None if not media_id else uuid.UUID(str(media_id)),
                "kind": kind,
                "confirmed": confirmed,
                "place": place,
                "possible": gps_place,
                "occurred": body.get("occurred_at"),
                "tz": tz_known,
                "needs": needs,
            },
        )
    return read_event(runtime, owner_id, event_id)


def confirm_event(runtime, owner_id, event_id, place_text: str) -> dict:
    """作用：用户确认地点后才成为到访。
    输入：runtime、owner_id、event_id、place_text。
    输出：事件字典。
    """
    if not place_text.strip():
        raise TripError(422, "INVALID_INPUT")
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(text("SELECT id FROM app.life_events WHERE id = :id"), {"id": event_id}).first()
        if row is None:
            raise TripError(404, "NOT_FOUND")
        conn.execute(
            text(
                """
                UPDATE app.life_events
                SET confirmed = true, kind = 'visited', place_text = :place, needs_confirmation = false
                WHERE id = :id
                """
            ),
            {"place": place_text, "id": event_id},
        )
    return read_event(runtime, owner_id, event_id)


def read_event(runtime, owner_id, event_id) -> dict:
    """作用：读取一条事件。
    输入：runtime、owner_id、event_id。
    输出：事件字典。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(text("SELECT * FROM app.life_events WHERE id = :id"), {"id": event_id}).mappings().first()
    if row is None:
        raise TripError(404, "NOT_FOUND")
    return _event_view(row)


def list_events(runtime, owner_id, confirmed: bool | None = None) -> dict:
    """作用：列出事件。confirmed 为真时只回到访。
    输入：runtime、owner_id、confirmed。
    输出：事件列表。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        if confirmed is True:
            rows = conn.execute(text("SELECT * FROM app.life_events WHERE confirmed = true ORDER BY created_at")).mappings().all()
        else:
            rows = conn.execute(text("SELECT * FROM app.life_events ORDER BY created_at")).mappings().all()
    return {"items": [_event_view(row) for row in rows]}


def list_visits(runtime, owner_id) -> dict:
    """作用：只列出已确认到访。
    输入：runtime、owner_id。
    输出：到访列表。
    """
    return list_events(runtime, owner_id, confirmed=True)


def queue_analyze(runtime, owner_id, media_ids: list[str]) -> dict:
    """作用：把已选图片排进看图队列。此时不发送。
    输入：runtime、owner_id、media_ids。
    输出：作业。超过 8 张拒绝。
    """
    if not media_ids or len(media_ids) > ANALYZE_MAX:
        raise TripError(422, "INVALID_INPUT")
    consent = read_scope_consent(runtime.engine, owner_id, runtime.environment, "cloud_image")
    job_id = uuid.uuid4()
    status = "queued" if consent["enabled"] else "blocked"
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text(
                """
                INSERT INTO app.analyze_jobs (
                  environment, id, owner_id, media_ids, consent_revision, status
                )
                VALUES (:environment, :id, :owner, :ids, :rev, :status)
                """
            ),
            {
                "environment": runtime.environment,
                "id": job_id,
                "owner": owner_id,
                "ids": json.dumps(media_ids),
                "rev": consent["revision"],
                "status": status,
            },
        )
    return {"job_id": str(job_id), "status": status, "vision_calls": 0}


async def run_analyze(runtime, owner_id, job_id) -> dict:
    """作用：发送前再查同意版本。撤销后不进入传输层。
    输入：runtime、owner_id、job_id。
    输出：作业结果。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(text("SELECT * FROM app.analyze_jobs WHERE id = :id"), {"id": job_id}).mappings().first()
    if row is None:
        raise TripError(404, "NOT_FOUND")
    consent = read_scope_consent(runtime.engine, owner_id, runtime.environment, "cloud_image")
    if not consent["enabled"]:
        with runtime.engine.begin() as conn:
            bind_user(conn, owner_id, runtime.environment)
            conn.execute(text("UPDATE app.analyze_jobs SET status = 'blocked', vision_calls = 0 WHERE id = :id"), {"id": job_id})
        return {"job_id": str(job_id), "status": "blocked", "vision_calls": 0, "network": False}
    media_ids = row["media_ids"] if isinstance(row["media_ids"], list) else json.loads(row["media_ids"])
    calls = 0
    captions = []
    from app.ai.gateway import execute  # 延迟导入，M00 不加载网关

    for offset in range(0, len(media_ids), ANALYZE_BATCH):
        batch = media_ids[offset:offset + ANALYZE_BATCH]
        again = read_scope_consent(runtime.engine, owner_id, runtime.environment, "cloud_image")
        if not again["enabled"]:
            with runtime.engine.begin() as conn:
                bind_user(conn, owner_id, runtime.environment)
                conn.execute(
                    text("UPDATE app.analyze_jobs SET status = 'blocked', vision_calls = :calls WHERE id = :id"),
                    {"calls": calls, "id": job_id},
                )
            return {"job_id": str(job_id), "status": "blocked", "vision_calls": calls, "captions": captions, "network": False}
        payload = {
            "task": "journal",  # M09 看图占用 journal 视觉额度，禁止 art
            "operation": "vision",
            "operation_id": f"vision-{job_id}-{offset}",
            "text": "描述画面，不要补写到访地点。",
            "consent": True,
            "allowed_ids": batch,
            "root_run_id": uuid.uuid4(),
        }
        result = await execute(runtime, owner_id, payload)
        calls += 1
        text_out = ""
        if result.get("output"):
            text_out = str(result["output"].get("text") or "")
        for media_id in batch:
            captions.append(_store_caption(runtime, owner_id, media_id, text_out, confirmed=False))
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text("UPDATE app.analyze_jobs SET status = 'sent', vision_calls = :calls WHERE id = :id"),
            {"calls": calls, "id": job_id},
        )
    return {"job_id": str(job_id), "status": "sent", "vision_calls": calls, "captions": captions, "network": False}


def confirm_caption(runtime, owner_id, caption_id) -> dict:
    """作用：确认说明后才进入个人索引。
    输入：runtime、owner_id、caption_id。
    输出：说明字典。
    """
    index_on = read_scope_consent(runtime.engine, owner_id, runtime.environment, "private_index")["enabled"]
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(text("SELECT * FROM app.media_captions WHERE id = :id"), {"id": caption_id}).mappings().first()
        if row is None:
            raise TripError(404, "NOT_FOUND")
        conn.execute(text("UPDATE app.media_captions SET confirmed = true WHERE id = :id"), {"id": caption_id})
    return {"caption_id": str(caption_id), "confirmed": True, "indexed": index_on}


def private_index(runtime, owner_id) -> dict:
    """作用：已确认且已授权进入个人索引的说明。
    输入：runtime、owner_id。
    输出：条目列表。
    """
    allowed = read_scope_consent(runtime.engine, owner_id, runtime.environment, "private_index")["enabled"]
    if not allowed:
        return {"items": []}
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text("SELECT id, media_id, text FROM app.media_captions WHERE confirmed = true ORDER BY created_at")
        ).mappings().all()
    return {"items": [{"caption_id": str(row["id"]), "media_id": str(row["media_id"]), "text": row["text"]} for row in rows]}


def journal_candidates(runtime, owner_id) -> dict:
    """作用：手账可用素材。只聊聊的短评不会出现。
    输入：runtime、owner_id。
    输出：照片和已授权短评。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        photos = conn.execute(
            text("SELECT id FROM app.media WHERE revoked_at IS NULL ORDER BY created_at")
        ).scalars().all()
        notes = conn.execute(
            text(
                """
                SELECT id, body, rating FROM app.quest_materials
                WHERE allowed_for_journal = true AND revoked_at IS NULL
                ORDER BY created_at
                """
            )
        ).mappings().all() if _table_exists(conn, "quest_materials") else []
    return {
        "photos": [str(item) for item in photos],
        "notes": [{"material_id": str(row["id"]), "text": row["body"], "rating": row["rating"]} for row in notes],
    }


def _table_exists(conn, name: str) -> bool:
    """作用：当前阶段可能还没有奇遇表。
    输入：conn、name。
    输出：是否存在。
    """
    row = conn.execute(text("SELECT to_regclass(:name)"), {"name": f"app.{name}"}).scalar()
    return row is not None


def _store_caption(runtime, owner_id, media_id, text_out, confirmed) -> dict:
    """作用：写入一条候选说明。
    输入：runtime、owner_id、media_id、text_out、confirmed。
    输出：说明字典。
    """
    caption_id = uuid.uuid4()
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text(
                """
                INSERT INTO app.media_captions (environment, id, owner_id, media_id, text, confirmed)
                VALUES (:environment, :id, :owner, :media_id, :text, :confirmed)
                """
            ),
            {
                "environment": runtime.environment,
                "id": caption_id,
                "owner": owner_id,
                "media_id": uuid.UUID(str(media_id)),
                "text": text_out,
                "confirmed": confirmed,
            },
        )
    return {"caption_id": str(caption_id), "media_id": str(media_id), "text": text_out, "confirmed": confirmed}


def _get_media(runtime, owner_id, media_id) -> dict:
    """作用：读取一条未删除素材。
    输入：runtime、owner_id、media_id。
    输出：行字典。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text("SELECT * FROM app.media WHERE id = :id AND revoked_at IS NULL"),
            {"id": media_id},
        ).mappings().first()
    if row is None:
        raise TripError(404, "NOT_FOUND")
    return dict(row)


def _event_view(row) -> dict:
    """作用：事件对外形状。
    输入：row。
    输出：字典。
    """
    return {
        "event_id": str(row["id"]),
        "kind": row["kind"],
        "confirmed": bool(row["confirmed"]),
        "place_text": row["place_text"],
        "possible_place": row["possible_place"],
        "needs_confirmation": bool(row["needs_confirmation"]),
        "media_id": None if row["media_id"] is None else str(row["media_id"]),
    }


def _abs(runtime, key: str) -> Path:
    """作用：把对象键落到私有目录内。
    输入：runtime、key。
    输出：绝对路径。
    """
    root = Path(runtime.private_dir) / "media" / runtime.environment
    path = (root / key).resolve()
    path.relative_to(root.resolve())  # 防止键名跳出目录
    return path


def _write_bytes(runtime, key: str, data: bytes) -> None:
    """作用：写入私有文件，权限随目录。
    输入：runtime、key、data。
    输出：无。
    """
    path = _abs(runtime, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _read_bytes(runtime, key: str) -> bytes | None:
    """作用：读取私有文件。
    输入：runtime、key。
    输出：字节或空。
    """
    if not key:
        return None
    path = _abs(runtime, key)
    if not path.is_file():
        return None
    return path.read_bytes()
