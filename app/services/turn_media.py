"""对话附带图片：校验归属、看图写说明，并把照片记为手账素材。"""
import re
import uuid

from sqlalchemy import text

from app.agents.companion.reminders import read_scope_consent
from app.journal.moments import record_quotes
from app.media.service import queue_analyze, run_analyze
from app.services.trips import TripError, bind_user

MAX_TURN_MEDIA = 4
_GENERIC_TEXT = re.compile(r"^(?:看这张照片|看看这张照片|看图|看下这张照片|照片|这张照片|发你一张照片|给你看张照片)[。！!，,~～\s]*$")


def _clean_ids(media_ids) -> list[str]:
    found = []
    for raw in media_ids or []:
        try:
            value = str(uuid.UUID(str(raw)))
        except (ValueError, AttributeError):
            continue
        if value not in found:
            found.append(value)
    return found[:MAX_TURN_MEDIA]


def _owned_media(runtime, owner_id, trip_id, ids: list[str]) -> list[dict]:
    if not ids:
        return []
    placeholders = ", ".join(f":id{index}" for index in range(len(ids)))
    params = {f"id{index}": value for index, value in enumerate(ids)}
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                f"""
                SELECT id, trip_id FROM app.media
                WHERE id IN ({placeholders}) AND revoked_at IS NULL
                """
            ),
            params,
        ).mappings().all()
    by_id = {str(row["id"]): row for row in rows}
    missing = [value for value in ids if value not in by_id]
    if missing:
        raise TripError(404, "NOT_FOUND")
    if trip_id is not None:
        for row in rows:
            bound = row.get("trip_id")
            if bound is not None and str(bound) != str(trip_id):
                raise TripError(404, "NOT_FOUND")
    return [dict(by_id[value]) for value in ids]


async def analyze_turn_media(runtime, owner_id, trip_id, spoken: str, media_ids) -> dict:
    """作用：处理本轮对话附带的照片。
    先校验图片属于当前用户和行程；开启看图授权时生成画面说明，并把说明记为手账素材；
    素材以 source=photo、source_ref=媒体编号保存，生成手账时会自动把对应照片贴到该段。
    输入：runtime、owner_id、可空 trip_id、用户原话、media_ids。
    输出：含 media_ids、photos、recorded、note 的字典。
    """
    ids = _clean_ids(media_ids)
    if not ids:
        return {"media_ids": [], "photos": [], "recorded": [], "note": ""}
    rows = _owned_media(runtime, owner_id, trip_id, ids)
    captions: dict[str, str] = {}
    vision_blocked = False
    if read_scope_consent(runtime.engine, owner_id, runtime.environment, "cloud_image").get("enabled"):
        try:
            queued = queue_analyze(runtime, owner_id, ids)
            if queued.get("status") == "blocked":
                vision_blocked = True
            else:
                ran = await run_analyze(runtime, owner_id, queued["job_id"])
                if ran.get("status") == "blocked":
                    vision_blocked = True
                for item in ran.get("captions") or []:
                    if not isinstance(item, dict):
                        continue
                    media_id = str(item.get("media_id") or "")
                    caption = str(item.get("text") or "").strip()
                    if media_id and caption:
                        captions[media_id] = caption
        except TripError:
            vision_blocked = True
        except Exception:
            vision_blocked = True
    else:
        vision_blocked = True

    clean_spoken = (spoken or "").strip()
    meaningful_text = bool(clean_spoken) and len(clean_spoken) >= 3 and not _GENERIC_TEXT.fullmatch(clean_spoken)
    photos = []
    recorded = []
    for row in rows:
        media_id = str(row["id"])
        caption = captions.get(media_id, "")
        quote = caption or (clean_spoken if meaningful_text else "")
        if quote and trip_id is not None:
            saved = record_quotes(runtime, owner_id, trip_id, [quote], source="photo", source_ref=media_id)
            for item in saved.get("items") or []:
                if isinstance(item, dict) and item.get("action") in {"add", "keep"}:
                    recorded.append({"media_id": media_id, "moment_id": str(item.get("id") or ""), "quote": quote})
                    break
        photos.append(
            {
                "media_id": media_id,
                "url": f"/api/v1/media/{media_id}/preview",
                "caption": caption,
                "recorded": bool(quote and trip_id is not None),
            }
        )
    if recorded:
        note = "已收到照片并记入手账素材：" + "；".join(str(item["quote"]) for item in recorded[:2])
    elif vision_blocked:
        note = "照片已保存到素材。还没有开启看图授权，暂时不能写画面说明；开启后我再补上。"
    else:
        note = "照片已保存到素材，还没有可写入的文字说明。"
    return {"media_ids": ids, "photos": photos, "recorded": recorded, "note": note}
