"""把对话里的记录/照片直接加入现有手账。

作用：用户明确说“加入手账/写进手账/把这张图和文案加到现有手账”时，
不新建一本手账，而是在最近一本手账末尾追加一页，并给对应的照片绑定 photoIds。
"""
from __future__ import annotations

import re
import uuid

from sqlalchemy import text

from app.journal.book import (
    PACKS,
    _natural_phrase,
    _page_compose,
    generate_book,
    latest_book_id,
    read_journal,
)
from app.journal.moments import recall_moments, record_quotes
from app.services.trips import TripError, bind_user, read_trip

_MOMENT_ID_RE = re.compile(r"(?<![A-Za-z0-9])m(\d+)(?![A-Za-z0-9])", re.I)
_BARE_MOMENT_ID_RE = re.compile(r"^(?:m|M)\d+$")
_ADD_TO_JOURNAL_RE = re.compile(
    r"(?:加入|加进|写进|写入|放进|收进|加到|补到|放到|编进|编到).{0,12}(?:现有|这本|这趟|当前|我的)?手账"
    r"|(?:现有|现有这本|当前)手账(?:中|里|内)?"
)
_QUESTION_RE = re.compile(r"(吗|怎么|如何|为什么|能不能|可不可以|要不要|是否|哪[一条页个]|什么)")
_NEGATIVE_RE = re.compile(r"(先不|不要|别|取消|不用|不加入|不写|没让|没有让|不存在|找不到)")
_SHORT_PROPOSAL_RE = re.compile(r"(缩略|精简|缩短|改写|删减|100\s*字|字以内|字版|版本)")
_REFERS_PROPOSAL_RE = re.compile(r"(这个|这版|这段|文案|缩略|精简|版本|按照|就这个|以上)")
_PHOTO_REF_RE = re.compile(r"(图片|照片|配图|图文|卡片|这张图|上图)")


def is_add_to_journal_request(text: str) -> bool:
    """作用：判断用户是不是在要求把记录/图片/文案加入手账。
    输入：用户原话。
    输出：是加入手账的明确命令则为真。
    """
    value = (text or "").strip()
    if not value or len(value) > 120:
        return False
    if _NEGATIVE_RE.search(value):
        return False
    if _QUESTION_RE.search(value):
        return False
    return bool(_ADD_TO_JOURNAL_RE.search(value))


def has_addable_target(runtime, owner_id, trip_id, spoken: str, thread_id=None) -> bool:
    """作用：快捷加入手账前确认至少能找到一条可加入的记录或可提取的缩略文案。
    输入：runtime、归属、行程、原话、线程。
    输出：能解析出目标则为真，否则交给统一 Agent 处理。
    """
    try:
        recalled = recall_moments(runtime, owner_id, trip_id, view="details")
        moments = [item for item in (recalled.get("items") or []) if isinstance(item, dict)]
        ids = [f"m{match.group(1)}" for match in _MOMENT_ID_RE.finditer(spoken or "")]
        if ids:
            by_id = {str(item.get("id") or "").lower() for item in moments}
            return any(mid.lower() in by_id for mid in ids)
        messages = _latest_messages(runtime, owner_id, thread_id)
        proposal_text = _shortened_text_from_messages(messages)
        if proposal_text and _REFERS_PROPOSAL_RE.search(spoken or ""):
            return True
        if _PHOTO_REF_RE.search(spoken or ""):
            return any(str(item.get("source") or "") == "photo" for item in moments)
        return bool(moments)
    except Exception:
        return False


def is_bare_moment_selection(text: str) -> bool:
    """作用：判断用户是不是只回复了一个记录编号（如 M7）。
    输入：用户原话。
    输出：是否为单独编号。
    """
    return bool(_BARE_MOMENT_ID_RE.fullmatch((text or "").strip()))


def _latest_messages(runtime, owner_id, thread_id, limit: int = 10) -> list[dict]:
    if thread_id is None:
        return []
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                """
                SELECT seq, role, body FROM app.messages
                WHERE environment = :environment AND thread_id = :thread_id
                ORDER BY seq DESC LIMIT :limit
                """
            ),
            {"environment": runtime.environment, "thread_id": thread_id, "limit": limit},
        ).mappings().all()
    return [dict(row) for row in reversed(rows)]


def _shortened_text_from_messages(messages: list[dict]) -> str:
    """作用：从最近一条助手给出的缩略文案里取出正文。
    输入：最近消息列表。
    输出：候选文案；没有则空串。
    """
    for row in reversed(messages or []):
        if str(row.get("role") or "") != "assistant":
            continue
        body = str(row.get("body") or "").strip()
        if not body or len(body) > 800 or not _SHORT_PROPOSAL_RE.search(body):
            continue
        if "：" in body:
            tail = body.split("：", 1)[1].strip()
        elif ":" in body:
            tail = body.split(":", 1)[1].strip()
        else:
            continue
        tail = re.split(r"\n\s*(?:如需|需要|希望|告诉我|还|可以)", tail)[0].strip()
        tail = tail.strip(" \"'“”「」『』")
        if 4 <= len(tail) <= 300:
            return tail
    return ""


def _book_refs(journal: dict | None) -> set[str]:
    refs: set[str] = set()
    book = (journal or {}).get("book") or {}
    for page in book.get("pages") or []:
        refs.update(str(ref) for ref in (page.get("refs") or []))
        for section in (page.get("compose") or {}).get("sections") or []:
            refs.update(str(ref) for ref in (section.get("refs") or []))
    return refs


def _book_photo_ids(journal: dict | None) -> set[str]:
    used: set[str] = set()
    book = (journal or {}).get("book") or {}
    for page in book.get("pages") or []:
        for section in (page.get("compose") or {}).get("sections") or []:
            used.update(str(pid) for pid in (section.get("photoIds") or []))
    return used


def _moment_number(value: str) -> int | None:
    match = re.fullmatch(r"m(\d+)", str(value or "").strip(), re.I)
    return int(match.group(1)) if match else None


def _valid_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError):
        return False


def _latest_unused_photo(moments: list[dict], used_media: set[str]) -> str:
    for item in reversed(moments):
        if str(item.get("source") or "") != "photo":
            continue
        ref = str(item.get("source_ref") or "").strip()
        if ref and _valid_uuid(ref) and ref not in used_media:
            return ref
    return ""


def _latest_photo(moments: list[dict]) -> str:
    for item in reversed(moments):
        if str(item.get("source") or "") != "photo":
            continue
        ref = str(item.get("source_ref") or "").strip()
        if ref and _valid_uuid(ref):
            return ref
    return ""


def _resolve_targets(
    runtime,
    owner_id,
    trip_id,
    spoken: str,
    thread_id,
    source_ids: list[str] | None,
    explicit_media_ids: list[str] | None,
) -> tuple[list[dict], dict[str, list[str]]]:
    """作用：把用户原话解析成要加入手账的记录和对应照片。
    输入：runtime、归属、行程、原话、线程、可选显式来源/照片 ID。
    输出：(记录列表, {记录ID: [照片ID]})。
    """
    recalled = recall_moments(runtime, owner_id, trip_id, view="details")
    moments = [item for item in (recalled.get("items") or []) if isinstance(item, dict)]
    journal_id = latest_book_id(runtime, owner_id, trip_id)
    current = read_journal(runtime, owner_id, journal_id) if journal_id is not None else None
    in_book = _book_refs(current)
    used_media = _book_photo_ids(current)
    wanted_ids = [str(item).strip().lower() for item in (source_ids or []) if str(item).strip()]
    if not wanted_ids:
        wanted_ids = [f"m{match.group(1)}" for match in _MOMENT_ID_RE.finditer(spoken or "")]

    targets: list[dict] = []
    photos: dict[str, list[str]] = {}
    if wanted_ids:
        by_id = {str(item.get("id") or "").lower(): item for item in moments}
        for mid in wanted_ids:
            item = by_id.get(mid)
            if item is not None and item not in targets:
                targets.append(item)
    else:
        messages = _latest_messages(runtime, owner_id, thread_id)
        proposal_text = _shortened_text_from_messages(messages)
        use_proposal = bool(proposal_text) and bool(_REFERS_PROPOSAL_RE.search(spoken or ""))
        if use_proposal:
            existing = next((item for item in moments if str(item.get("quote") or "").strip() == proposal_text), None)
            if existing is None:
                photo_hint = _latest_unused_photo(moments, used_media) or _latest_photo(moments)
                recorded = record_quotes(
                    runtime,
                    owner_id,
                    trip_id,
                    [proposal_text],
                    source="photo" if photo_hint else "chat",
                    source_ref=photo_hint,
                )
                new_id = ""
                for item in recorded.get("items") or []:
                    if isinstance(item, dict) and item.get("id"):
                        new_id = str(item["id"])
                        break
                refreshed = recall_moments(runtime, owner_id, trip_id, view="details")
                moments = [item for item in (refreshed.get("items") or []) if isinstance(item, dict)]
                existing = next((item for item in moments if str(item.get("id") or "") == new_id), None) or next(
                    (item for item in moments if str(item.get("quote") or "").strip() == proposal_text), None
                )
            if existing is not None:
                targets.append(existing)
        else:
            unbound = [item for item in moments if str(item.get("id") or "") not in in_book]
            text_cue = bool(re.search(r"(文案|文字|文档|这段|这个版本)", spoken or ""))
            if text_cue and unbound:
                text_targets = [item for item in unbound if str(item.get("source") or "") != "photo"]
                pool = text_targets or unbound
            elif _PHOTO_REF_RE.search(spoken or ""):
                photo_targets = [item for item in unbound if str(item.get("source") or "") == "photo"]
                pool = photo_targets or unbound or [item for item in moments if str(item.get("source") or "") == "photo"]
            else:
                pool = unbound or moments
            if pool:
                targets.append(pool[-1])

    for item in targets:
        moment_id = str(item.get("id") or "")
        collected: list[str] = []
        for mid in explicit_media_ids or []:
            if _valid_uuid(mid) and mid not in collected:
                collected.append(mid)
        if str(item.get("source") or "") == "photo":
            ref = str(item.get("source_ref") or "").strip()
            if _valid_uuid(ref) and ref not in collected:
                collected.append(ref)
        if not collected:
            wants_photo = bool(_PHOTO_REF_RE.search(spoken or "")) or bool(_REFERS_PROPOSAL_RE.search(spoken or ""))
            if not wants_photo:
                # 该文字记录比最近一张照片更新（例如五亭桥照片说明的缩略文案），自动配上那张未入账的照片。
                target_no = _moment_number(moment_id)
                photo_nos = [_moment_number(str(item.get("id") or "")) for item in moments if str(item.get("source") or "") == "photo"]
                latest_photo_no = max([num for num in photo_nos if num is not None], default=None)
                if target_no is not None and latest_photo_no is not None and target_no > latest_photo_no:
                    wants_photo = True
            if wants_photo:
                hint = _latest_unused_photo(moments, used_media) or _latest_photo(moments)
                if hint:
                    collected.append(hint)
        if collected:
            photos[moment_id] = collected[:4]
    return targets, photos


async def add_moments_from_chat(
    runtime,
    owner_id,
    trip_id,
    spoken: str,
    key: str,
    *,
    thread_id=None,
    source_ids: list[str] | None = None,
    media_ids: list[str] | None = None,
) -> dict:
    """作用：把对话记录/照片/缩略文案直接写入最近一本手账（没有手账时先生成一本文）。
    输入：runtime、归属、行程、原话、幂等前缀、线程、可选来源/照片 ID。
    输出：{"journal": 手账视图, "appended": bool, "already": bool, "text": 回复文本}。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    targets, photos = _resolve_targets(runtime, owner_id, trip_id, spoken, thread_id, source_ids, media_ids)
    if not targets:
        return {"journal": None, "appended": False, "already": False, "text": "还没有可以加入手账的记录；先发一条记录或照片给我吧。"}

    journal_id = latest_book_id(runtime, owner_id, trip_id)
    if journal_id is None:
        # 没有手账时按当前素材生成第一本。
        built = await generate_book(runtime, owner_id, trip_id, f"{key}-journal-add", {"text": "", "may_generate": True, "record_spoken": False})
        _drop_pending(runtime, owner_id, trip_id)
        return {"journal": built, "appended": True, "already": False, "text": "已把记录加入手账，并生成了手账。可以去手账页查看。"}

    result = None
    changed_pages: list[str] = []
    already_all = True
    for item in targets:
        step = append_moment_to_book(
            runtime,
            owner_id,
            trip_id,
            item,
            media_ids=photos.get(str(item.get("id") or ""), []),
        )
        result = step["journal"]
        if step.get("appended"):
            changed_pages.append(str(step.get("page_id") or ""))
            already_all = False
    _drop_pending(runtime, owner_id, trip_id)
    journal = result or read_journal(runtime, owner_id, journal_id)
    quote = str(targets[-1].get("quote") or "").strip()
    short_quote = quote if len(quote) <= 24 else quote[:24] + "…"
    has_photo = any(photos.get(str(item.get("id") or "")) for item in targets)
    if already_all:
        text = f"「{short_quote}」已经在现有手账里了" + ("，照片也补齐了。" if has_photo else "，没有重复添加。")
    else:
        page_count = len((journal.get("book") or {}).get("pages") or [])
        text = f"已把「{short_quote}」加入现有手账" + ("并配上照片" if has_photo else "") + f"，现在是第 {page_count} 页。可以去手账页查看。"
    return {"journal": journal, "appended": bool(changed_pages), "already": already_all, "text": text}


def _drop_pending(runtime, owner_id, trip_id) -> None:
    try:
        from app.services.pending_cards import merge_pending, read_pending

        before = read_pending(runtime, owner_id, trip_id) or {}
        if not any(key_name in before for key_name in ("journal_preview", "journal", "ask", "spoken")):
            return
        after = {key_name: value for key_name, value in before.items() if key_name not in {"journal_preview", "journal", "ask", "spoken"}}
        merge_pending(runtime, owner_id, trip_id, before, after)
    except Exception:
        return


def append_moment_to_book(runtime, owner_id, trip_id, moment: dict, *, media_ids: list[str] | None = None) -> dict:
    """作用：在最近一本手账末尾追加一页并绑定照片；不新建手账。
    输入：runtime、归属、行程、记录、可选照片 ID。
    输出：{"journal": 手账视图, "appended": bool, "already": bool, "page_id": 页ID}。
    """
    journal_id = latest_book_id(runtime, owner_id, trip_id)
    if journal_id is None:
        raise TripError(404, "NO_JOURNAL")
    from app.journal.service import _commit_version, _load_current, _payload

    journal_row, version = _load_current(runtime, owner_id, journal_id)
    payload = _payload(version)
    book = payload.get("book")
    current = read_journal(runtime, owner_id, journal_id)
    if not isinstance(book, dict):
        book = current.get("book") if isinstance(current.get("book"), dict) else {}
    if not isinstance(book, dict):
        raise TripError(409, "NO_BOOK")
    book = dict(book)
    pages = [dict(page) for page in (book.get("pages") or []) if isinstance(page, dict)]
    moment_id = str(moment.get("id") or "")
    extra_photos = [str(mid) for mid in (media_ids or []) if _valid_uuid(mid)]

    def _attach(section: dict) -> bool:
        if not extra_photos:
            return False
        existing = [str(pid) for pid in (section.get("photoIds") or []) if pid]
        merged = list(existing)
        for mid in extra_photos:
            if mid not in merged:
                merged.append(mid)
        if merged[:4] == existing:
            return False
        section["photoIds"] = merged[:4]
        return True

    for page in pages:
        compose = dict(page.get("compose") or {})
        sections = [dict(sec) for sec in (compose.get("sections") or []) if isinstance(sec, dict)]
        touched = False
        for section in sections:
            if moment_id in [str(ref) for ref in (section.get("refs") or [])]:
                touched = _attach(section) or touched
        if touched:
            compose["sections"] = sections
            page["compose"] = compose
            book["pages"] = pages
            payload["book"] = book
            from app.journal.service import refresh_current_fields

            refresh_current_fields(payload)
            _commit_version(runtime, owner_id, journal_id, int(journal_row["current_revision"]) + 1, payload)
            return {
                "journal": read_journal(runtime, owner_id, journal_id),
                "appended": False,
                "already": True,
                "page_id": str(page.get("page_id") or ""),
            }
        if moment_id in [str(ref) for ref in (page.get("refs") or [])]:
            # 页级引用但段落缺失时，补一个带照片的段落。
            compose.setdefault("sections", [])
            sections.append(
                {
                    "id": f"section_{len(sections) + 1:02d}",
                    "originalText": str(moment.get("quote") or ""),
                    "title": _natural_phrase(str(moment.get("quote") or "这一刻"), 10, fallback="这一刻"),
                    "content": str(moment.get("quote") or "")[:80],
                    "photoIds": extra_photos[:4],
                    "layout": "letter",
                    "refs": [moment_id],
                }
            )
            compose["sections"] = sections
            page["compose"] = compose
            book["pages"] = pages
            payload["book"] = book
            from app.journal.service import refresh_current_fields

            refresh_current_fields(payload)
            _commit_version(runtime, owner_id, journal_id, int(journal_row["current_revision"]) + 1, payload)
            return {
                "journal": read_journal(runtime, owner_id, journal_id),
                "appended": False,
                "already": True,
                "page_id": str(page.get("page_id") or ""),
            }

    quote = str(moment.get("quote") or "").strip() or "这一刻"
    heading = _natural_phrase(quote, 10, fallback="这一页")
    pack = PACKS[len(pages) % len(PACKS)] if PACKS else "paper"
    compose = _page_compose(heading, "solo", pack, [moment], [], "script")
    section = (compose.get("sections") or [{}])[0]
    if extra_photos:
        merged = [str(pid) for pid in (section.get("photoIds") or []) if pid]
        for mid in extra_photos:
            if mid not in merged:
                merged.append(mid)
        section["photoIds"] = merged[:4]
    existing_ids = {str(page.get("page_id") or "") for page in pages}
    number = len(pages) + 1
    while f"page_{number}" in existing_ids:
        number += 1
    page_id = f"page_{number}"
    pages.append(
        {
            "page_id": page_id,
            "title": heading,
            "layout": "solo",
            "pack": pack,
            "refs": [moment_id],
            "compose": compose,
        }
    )
    book["pages"] = pages
    book["page_count"] = len(pages)
    payload["book"] = book
    from app.journal.service import refresh_current_fields

    refresh_current_fields(payload)
    _commit_version(runtime, owner_id, journal_id, int(journal_row["current_revision"]) + 1, payload)
    return {
        "journal": read_journal(runtime, owner_id, journal_id),
        "appended": True,
        "already": False,
        "page_id": page_id,
    }
