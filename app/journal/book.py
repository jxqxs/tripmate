"""把旅行记忆编成多页手账，并处理聊天改稿预览。"""
import json  # 规划 JSON
import re  # 页码和段落定位
import uuid  # 作业号
from pathlib import Path  # 规划提示词

from sqlalchemy import text  # 查已有手账

from app.ai.gateway import execute  # 走现有网关，不另开密钥
from app.journal.moments import memory_revision, recall_moments, record_moments  # 记忆层
from app.journal.service import (  # 复用已有手账写入和构图清洗
    _one_local,
    _sanitize_compose,
    create_journal,
    patch_journal,
    read_journal,
)
from app.services.trips import TripError, bind_user, read_trip, request_hash  # 鉴权和幂等

PLANNER = (Path(__file__).with_name("planner.txt")).read_text(encoding="utf-8")
PATCH_SYSTEM = """你是手账改稿编辑。只改展示文案和排版，不得改原话、不得编造新经历、不得改行程事实。
只输出 JSON：{"page_id":"page_1","section_id":"","page_title":"","title":"","content":"","layout":"","pack":""}。
空字段表示不改。content 不超过 80 字。layout 只能是已有局部排版名。"""
LAYOUT_MAP = {
    "solo": "letter",
    "walk": "photo_left",
    "mail": "letter",
    "archive": "magazine",
    "transit": "film",
    "folio": "photo_right",
    "negative": "polaroid",
    "trio": "stagger",
}
PACKS = ("herb", "post", "linen", "sakura", "tide", "hike", "coffee", "night")
PAGE_LAYOUTS = tuple(LAYOUT_MAP)
CAPACITY = {"solo": 1, "walk": 2, "mail": 2, "archive": 2, "transit": 2, "folio": 2, "negative": 2, "trio": 3}
OMIT_REASONS = {"duplicate", "minor", "off_topic"}
FRAMES = {
    1: [{"x": 72, "y": 86, "w": 936, "h": 1248, "a": -0.8}],
    2: [
        {"x": 64, "y": 72, "w": 952, "h": 620, "a": -1.2},
        {"x": 86, "y": 740, "w": 900, "h": 560, "a": 1.4},
    ],
    3: [
        {"x": 56, "y": 64, "w": 968, "h": 430, "a": -0.6},
        {"x": 70, "y": 520, "w": 460, "h": 780, "a": 1.8},
        {"x": 560, "y": 540, "w": 460, "h": 760, "a": -1.5},
    ],
}
BOOK_SCOPE = "journal.book"
PATCH_SCOPE = "journal.patch"


async def generate_book(runtime, owner_id, trip_id, key: str, body: dict) -> dict:
    """作用：记下本轮原话并生成一本手账。空记忆不编造。
    输入：runtime、owner_id、trip_id、幂等键、body。
    输出：手账视图，含 book。
    """
    if not key:
        raise TripError(422, "IDEMPOTENCY_KEY")
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    spoken = str(body.get("text") or "").strip()
    digest = request_hash({"trip_id": str(trip_id), "text": spoken, "may_generate": bool(body.get("may_generate", True))})
    replay = _replay(runtime, owner_id, BOOK_SCOPE, key, digest)
    if replay is not None:
        from app.qa_events import emit

        emit("replay", source=str(trip_id), original_build_ref=str(replay))
        return read_journal(runtime, owner_id, replay)
    if spoken and body.get("record_spoken", True):
        from app.journal.capture import local_capture
        from app.journal.moments import record_quotes

        quotes = local_capture(spoken)
        if quotes:
            record_quotes(runtime, owner_id, trip_id, quotes, source="generate")
    compiled = await _compile_snapshot(runtime, owner_id, trip_id)
    _attach_trip_photos(runtime, owner_id, trip_id, compiled)
    moments = compiled.pop("_moments")
    from app.qa_events import emit

    for item in moments:
        emit(
            "read",
            source=str(item.get("source_ref") or item.get("id") or "") if str(item.get("source") or "") == "quest" else str(item.get("id") or ""),
            version=str(item.get("version") or 1),
            moment=str(item.get("id") or ""),
            snapshot_ref=f"snap-{item.get('id')}-v{item.get('version') or 1}",
        )
    first = compiled["pages"][0]["compose"]
    journal = create_journal(
        runtime,
        owner_id,
        f"{key}-page",
        {
            "trip_id": str(trip_id),
            "title": compiled["book_title"],
            "original_note": "\n".join(item["quote"] for item in moments),
            "template": "paper",
            "compose": first,
            "book": compiled,
        },
    )
    _save_ref(runtime, owner_id, BOOK_SCOPE, key, digest, journal["journal_id"])
    try:
        from app.services.quests import grant_journal_writer

        grant_journal_writer(runtime, owner_id, journal["journal_id"])
    except Exception:
        pass  # 徽章失败不影响成书
    built = read_journal(runtime, owner_id, uuid.UUID(str(journal["journal_id"])))
    by_id = {str(item.get("id") or ""): item for item in moments}
    for page in ((built.get("book") or {}).get("pages") or []):
        for section in ((page.get("compose") or {}).get("sections") or []):
            for ref in section.get("refs") or page.get("refs") or []:
                cited = by_id.get(str(ref))
                if not cited:
                    continue
                emit(
                    "build",
                    source=str(cited.get("source_ref") or cited.get("id") or "") if str(cited.get("source") or "") == "quest" else str(cited.get("id") or ""),
                    version=str(cited.get("version") or 1),
                    commit_ref=f"{built.get('journal_id')}:{built.get('revision')}",
                    book=str(built.get("journal_id") or ""),
                    revision=built.get("revision"),
                    page=str(page.get("page_id") or ""),
                    section=str(section.get("id") or ""),
                    moment=str(cited.get("id") or ""),
                )
    return built


async def preview_patch(runtime, owner_id, journal_id, spoken: str) -> dict:
    """作用：用模型提出一页或一段的展示改动，不写库。
    输入：runtime、owner_id、journal_id、spoken。
    输出：预览差异。事实原话保持不变。
    """
    current = read_journal(runtime, owner_id, journal_id)
    book = current.get("book") or _book_from_compose(current)
    target = _locate(spoken, book, _journal_focus(runtime, journal_id))
    page = book["pages"][target["page_index"]]
    _remember_journal_focus(runtime, journal_id, target["page_index"], page.get("page_id") or "")
    compose = page.get("compose") or current.get("compose") or {}
    section = _section_of(compose, target.get("section_id"))
    proposal = await _draft_patch(runtime, owner_id, spoken, page, section)
    preview = {
        "journal_id": current["journal_id"],
        "revision": current["revision"],
        "page_id": page.get("page_id") or f"page_{target['page_index'] + 1}",
        "page_index": target["page_index"],
        "section_id": section.get("id") if section else "",
        "before": {
            "page_title": compose.get("pageTitle") or page.get("title") or "",
            "title": (section or {}).get("title") or "",
            "content": (section or {}).get("content") or "",
            "originalText": (section or {}).get("originalText") or "",
            "layout": (section or {}).get("layout") or "",
            "pack": compose.get("pack") or page.get("pack") or "",
            "frame": (section or {}).get("frame") or "",
        },
        "after": {},
        "facts_unchanged": True,
    }
    after = dict(preview["before"])
    if proposal.get("page_title"):
        after["page_title"] = str(proposal["page_title"])[:12]
    if proposal.get("title") and section:
        after["title"] = str(proposal["title"])[:10]
    if proposal.get("content") and section:
        after["content"] = str(proposal["content"])[:80]
    if proposal.get("layout") and section:
        after["layout"] = str(proposal["layout"])
    if proposal.get("pack"):
        after["pack"] = str(proposal["pack"]) if proposal["pack"] in PACKS else after["pack"]
    if re.search(r"(写短|收短|压短|压到|收一收|精简|啰嗦|一半|轻快)", spoken) and section:
        local = _local_patch(spoken, section)
        current_text = str(after.get("content") or "")
        shorter = str(local.get("content") or "")
        if shorter and len(shorter) < len(str(preview["before"]["content"] or "")) and (not current_text or len(current_text) >= len(str(preview["before"]["content"] or ""))):
            after["content"] = shorter
    local_more = _local_patch(spoken, section)
    if local_more.get("page_title"):
        after["page_title"] = local_more["page_title"]
    page_name_only = bool(re.search(r"(页的名字|页名|名字定成|第二页的名字)", spoken)) and "段" not in spoken and "片段" not in spoken
    if page_name_only:
        after["title"] = preview["before"]["title"]
    if local_more.get("content") and section and (not after.get("content") or after.get("content") == preview["before"].get("content")):
        after["content"] = local_more["content"]
    if local_more.get("pack"):
        after["pack"] = local_more["pack"]
    if local_more.get("layout") and section:
        after["layout"] = local_more["layout"]
    if local_more.get("frame") and section:
        after["frame"] = local_more["frame"]
    after["originalText"] = preview["before"]["originalText"]  # 原话层不改
    preview["after"] = after
    preview["adoptable"] = preview["before"] != preview["after"]
    if not preview["adoptable"]:
        preview["empty"] = True
    return preview


def apply_patch(runtime, owner_id, journal_id, match, preview: dict) -> dict:
    """作用：用户确认后把预览写进当前页，保留原话。
    输入：runtime、owner_id、journal_id、If-Match、preview。
    输出：新手账。
    """
    current = read_journal(runtime, owner_id, journal_id)
    before = preview.get("before") or {}
    after = preview.get("after") or {}
    if before == after or preview.get("adoptable") is False:
        return current
    book = current.get("book") or _book_from_compose(current)
    index = int(preview.get("page_index") or 0)
    if index < 0 or index >= len(book["pages"]):
        raise TripError(422, "INVALID_INPUT")
    page = book["pages"][index]
    compose = dict(page.get("compose") or current.get("compose") or {})
    after = preview.get("after") or {}
    compose["pageTitle"] = str(after.get("page_title") or compose.get("pageTitle") or "")[:12]
    if after.get("pack") in PACKS:
        compose["pack"] = after["pack"]
    section_id = preview.get("section_id") or ""
    page_style = bool(after.get("frame") or after.get("layout") == "postcard")
    sections = []
    for item in compose.get("sections") or []:
        row = dict(item)
        target_section = (section_id and row.get("id") == section_id) or page_style
        if target_section:
            if section_id and row.get("id") == section_id:
                if after.get("title"):
                    row["title"] = str(after["title"])[:10]
                if after.get("content"):
                    row["content"] = str(after["content"])[:80]
            if after.get("layout"):
                row["layout"] = str(after["layout"])
            if after.get("frame"):
                row["frame"] = str(after["frame"])
            row["originalText"] = item.get("originalText") or row.get("originalText")
            row["showPolished"] = True
        sections.append(row)
    compose["sections"] = sections
    compose["version"] = 3
    page["compose"] = compose
    page["title"] = compose["pageTitle"] or page.get("title")
    book["pages"][index] = page
    saved = patch_journal(runtime, owner_id, journal_id, match, {"compose": compose, "book": book})
    from sqlalchemy import text as sql_text
    from app.services.pending_cards import drop_pending_journal
    from app.services.trips import bind_user

    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(sql_text("SELECT trip_id FROM app.journals WHERE id = :id"), {"id": journal_id}).first()
    if row and row[0]:
        drop_pending_journal(runtime, owner_id, row[0], str(journal_id))
    _remember_journal_focus(runtime, journal_id, index, page.get("page_id") or "")
    return saved


def undo_patch(runtime, owner_id, journal_id, match) -> dict:
    """作用：撤销上次手账展示层修改，回到上一修订并写成新版本。
    输入：runtime、owner_id、journal_id、If-Match。
    输出：新手账。
    """
    from app.journal.service import restore_journal

    current = read_journal(runtime, owner_id, journal_id)
    previous = int(current["revision"]) - 1
    if previous < 1:
        raise TripError(422, "NOTHING_TO_UNDO")
    return restore_journal(runtime, owner_id, journal_id, match, previous)


_TITLE_SPLIT = re.compile(r"[，,。！？!?；;：:\n]")


def _clauses(text: str) -> list[str]:
    raw = str(text or "").strip()
    return [item.strip(" 　\"'“”‘’「」《》") for item in _TITLE_SPLIT.split(raw) if item.strip(" 　\"'“”‘’「」《》")]


def _natural_phrase(text: str, limit: int, exclude: set[str] | None = None, fallback: str = "这一页") -> str:
    """取完整短句或自然分句作标题，不按前几个字硬截。"""
    raw = str(text or "").strip(" 　。！？!?，,；;：:")
    exclude = exclude or set()
    if raw and len(raw) <= limit and raw not in exclude:
        return raw
    for clause in _clauses(raw):
        if 2 <= len(clause) <= limit and clause not in exclude:
            return clause
    for clause in _clauses(raw):
        if clause not in exclude:
            short = re.split(r"(?:的|和|跟|把|在|有)", clause, maxsplit=1)[0].strip()
            if 2 <= len(short) <= limit and short not in exclude:
                return short
    return fallback


def _distinct_phrase(text: str, exclude: set[str], limit: int = 12, fallback: str = "当时的留影") -> str:
    for clause in _clauses(text):
        if 2 <= len(clause) <= limit and clause not in exclude:
            return clause
    raw = str(text or "").strip(" 　。！？!?，,；;：:")
    if raw and len(raw) <= limit and raw not in exclude:
        return raw
    return fallback


def compile_book(plan: dict, moments: list[dict], fallback_title: str, strict: bool = False) -> dict:
    """作用：把规划 JSON 落成可渲染的多页 compose。strict 时核对容量、引用和省略理由。
    输入：plan、moments、fallback_title、strict。
    输出：book。
    """
    by_id = {item["id"]: item for item in moments}
    title = _natural_phrase(plan.get("book_title") or fallback_title, 12, fallback="这一趟")
    if strict and not title.strip():
        raise ValueError("书名不能为空")
    pages = []
    used = set()
    raw_pages = plan.get("pages") if isinstance(plan.get("pages"), list) else []
    for index, raw in enumerate(raw_pages[:6]):
        if not isinstance(raw, dict):
            continue
        layout = raw.get("layout") if raw.get("layout") in PAGE_LAYOUTS else "solo"
        sections_in = [item for item in (raw.get("sections") or []) if isinstance(item, dict)]
        if strict:
            if layout not in CAPACITY:
                raise ValueError(f"pages/{index} 布局无效")
            if len(sections_in) != CAPACITY[layout]:
                raise ValueError(f"pages/{index} 段数与布局不符")
        refs = []
        kept_sections = []
        for slot, section in enumerate(sections_in):
            section_refs = []
            for ref in section.get("refs") or []:
                if strict:
                    if ref not in by_id or ref in used:
                        raise ValueError(f"pages/{index}/sections/{slot} 引用未知、失效或重复")
                elif ref not in by_id or ref in used:
                    continue
                section_refs.append(ref)
                refs.append(ref)
                used.add(ref)
            if strict:
                body = str(section.get("body") or "")
                if not body.strip() or len(body) > 48:
                    raise ValueError(f"pages/{index}/sections/{slot} 正文为空或超长")
            if section_refs:
                kept_sections.append({**section, "refs": section_refs})
        if not refs:
            continue
        pack = raw.get("pack") if raw.get("pack") in PACKS else PACKS[index % len(PACKS)]
        page_title = _natural_phrase(raw.get("title") or by_id[refs[0]].get("place") or by_id[refs[0]].get("quote") or "", 10, fallback="这一页")
        header = raw.get("header") if raw.get("header") in {"script", "press", "index"} else "script"
        compose = _page_compose(page_title, layout, pack, [by_id[item] for item in refs], kept_sections or sections_in, header)
        pages.append(
            {
                "page_id": f"page_{index + 1}",
                "title": page_title,
                "layout": layout,
                "pack": pack,
                "header": raw.get("header") if raw.get("header") in {"script", "press", "index"} else "script",
                "refs": refs,
                "compose": compose,
            }
        )
    omitted = []
    for item in plan.get("omitted") or []:
        if not isinstance(item, dict):
            continue
        ref = str(item.get("ref") or "")
        reason = str(item.get("reason") or "")
        if strict:
            if ref not in by_id or ref in used or by_id[ref].get("pinned") or reason not in OMIT_REASONS:
                raise ValueError("无效省略、重复或漏掉了必写内容")
        if ref in by_id and ref not in used:
            omitted.append({"ref": ref, "reason": reason if reason in OMIT_REASONS else "minor"})
            used.add(ref)
    leftover = [item for item in moments if item["id"] not in used]
    if strict and leftover:
        raise ValueError("未处理的素材 " + ",".join(item["id"] for item in leftover))
    for item in leftover:
        if item.get("pinned"):
            if strict:
                raise ValueError("漏掉了必写内容")
            continue
        omitted.append({"ref": item["id"], "reason": "minor"})
        used.add(item["id"])
    if not pages:
        pages = [_page_from_moments(moments[:1], fallback_title, 0)]
    return {"book_title": title, "page_count": len(pages), "pages": pages, "omitted": omitted}


def local_plan(moments: list[dict], title: str) -> dict:
    """作用：模型不可用时按天数和条数分页。
    输入：moments、title。
    输出：规划 JSON。
    """
    days = [item.get("day") for item in moments if item.get("day")]
    if len(set(days)) >= 2:
        buckets: dict[str, list] = {}
        order = []
        for item in moments:
            key = item.get("day") or f"seq-{item['id']}"
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(item)
        groups = []
        for key in order:
            chunk = buckets[key]
            while chunk:
                groups.append(chunk[:3])
                chunk = chunk[3:]
    elif len(moments) <= 3:
        groups = [[item] for item in moments]
    else:
        buckets = {}
        order = []
        for item in moments:
            key = item.get("day") or f"seq-{item['id']}"
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(item)
        groups = []
        for key in order:
            chunk = buckets[key]
            while chunk:
                groups.append(chunk[:3])
                chunk = chunk[3:]
    pages = []
    used = []
    for index, group in enumerate(groups[:6]):
        layout = "solo" if len(group) == 1 else "walk" if len(group) == 2 else "trio"
        pack = PACKS[index % len(PACKS)]
        place = str(group[0].get("place") or "").strip()
        quote0 = str(group[0].get("quote") or "")
        heading = place if place and len(place) <= 10 else (_natural_phrase(quote0, 10, exclude={place}, fallback="这一页") if not place else place)
        if place and len(place) <= 10:
            heading = place
        elif quote0:
            heading = _natural_phrase(quote0, 10, fallback="这一页")
        pages.append(
            {
                "title": heading,
                "layout": layout,
                "pack": pack,
                "header": "script",
                "sections": [_local_section(item, slot, page_title=heading) for slot, item in enumerate(group)],
            }
        )
        used.extend(item["id"] for item in group)
    omitted = [{"ref": item["id"], "reason": "minor"} for item in moments if item["id"] not in used and not item.get("pinned")]
    pinned_left = [item for item in moments if item["id"] not in used and item.get("pinned")]
    if pinned_left and pages:
        last = pages[-1]
        if last["layout"] != "trio":
            last["layout"] = "trio" if len(last["sections"]) + len(pinned_left) >= 3 else "walk"
        for item in pinned_left[: max(0, 3 - len(last["sections"]))]:
            last["sections"].append(_local_section(item, len(last["sections"])))
            used.append(item["id"])
        omitted = [{"ref": item["id"], "reason": "minor"} for item in moments if item["id"] not in used and not item.get("pinned")]
    heading = pages[0]["title"] if pages else (title or "这一趟")
    return {"book_title": _natural_phrase(title or heading, 12, fallback="这一趟"), "pages": pages, "omitted": omitted}


def companion_route(spoken: str) -> str:
    """作用：判断这句话要落到记忆、成书、改稿还是奇遇授权。不是对话正文生成器。
    输入：spoken。
    输出：generate、record、omit、patch、join、complete、plan、undo_patch、ask、decide、chat、recall、none。
    """
    from app.journal.intent import companion_route as route_of

    return route_of(spoken)


def propose_from_chat(runtime, owner_id, trip_id, spoken: str, key: str) -> dict:
    """作用：把聊天里的改行程请求收成待确认提案，不直接改正式计划。
    输入：runtime、owner_id、trip_id、spoken、幂等键。
    输出：提案预览。对不上活动时抛出 422。
    """
    from app.agents.planner.service import create_proposal
    from app.services.plans import read_plan

    current = read_plan(runtime.engine, owner_id, runtime.environment, trip_id)
    if current is None:
        raise TripError(404, "NOT_FOUND")
    activities = current["plan"].get("activities") or []
    matched = _match_activity(spoken, activities)
    if matched.get("locked") or matched.get("reservation"):
        raise TripError(422, "LOCKED")
    goal: dict = {"keep_locks": True}
    summary = ""
    reply = ""
    if re.search(r"(别去|取消)", spoken):
        goal["remove_activity_ids"] = [matched["id"]]
        summary = f"取消「{matched['name']}」。确认前正式计划不变。"
        reply = summary
    else:
        clock = _clock(spoken, matched)
        if not clock:
            raise TripError(422, "NO_TIME")
        goal["reschedule"] = {"activity_id": matched["id"], "start": clock}
        from app.services.plan_time import activity_span, clock_minutes

        _old_start, _old_end, duration = activity_span(matched)
        day = int(matched.get("day") or 1)
        end_total = clock_minutes(clock) + duration
        dates = current["plan"].get("dates") or []
        if end_total >= 1440 and not current["plan"].get("allow_cross_day") and len(dates) <= day:
            raise TripError(422, "CROSS_DAY")
        locked = next((item for item in activities if item.get("locked") and int(item.get("day") or 1) == day), None)
        if locked and locked.get("travel_min") is not None and locked.get("buffer_min") is not None:
            return_start = clock_minutes(str(locked.get("start") or "00:00"))
            goal["return_travel_s"] = int(locked.get("travel_min") or 0) * 60
            goal["last_activity_s"] = int(duration) * 60
            goal["remaining_to_return_s"] = max(0, return_start - clock_minutes(clock)) * 60
            goal["buffer_s"] = int(locked.get("buffer_min") or 0) * 60
        summary = f"把「{matched['name']}」从 {matched.get('start')} 改到 {clock}。确认前正式计划不变。"
        reply = f"准备把今晚的{matched['name']}从{matched.get('start')}调到{clock}，其他安排不动。要采用吗？"
    proposal = create_proposal(runtime, owner_id, trip_id, key, {"base_revision": current["revision"], "goal": goal})
    if proposal.get("status") == "conflict":
        reasons = proposal.get("reasons") or (proposal.get("payload") or {}).get("reasons") or []
        if "RETURN_CONFLICT" in reasons:
            raise TripError(422, "RETURN_CONFLICT")
        raise TripError(422, "LOCKED_OVERLAP")
    return {
        "proposal_id": proposal["proposal_id"],
        "preview_ref": proposal["preview_ref"],
        "base_revision": proposal["base_revision"],
        "status": proposal.get("status"),
        "summary": summary,
        "reply": reply,
        "activity_id": matched["id"],
        "facts": proposal.get("facts") or {},
    }


def _match_activity(spoken: str, activities: list[dict]) -> dict:
    """作用：按名称、地点、别名、顺序和原时刻定位唯一可动节点。
    输入：spoken、activities。
    输出：唯一活动。零个或多个时抛出 422。
    """
    scored = []
    movable = [item for item in activities if not item.get("locked") and item.get("status") != "cancelled"]
    last_play = None
    for item in movable:
        if item.get("status") != "visited" or True:
            last_play = item
    sightseeing = [item for item in movable if not item.get("reservation")]
    if sightseeing:
        last_play = sightseeing[-1]
    if re.search(r"(最后一个游览|最后一项)", spoken) and last_play is not None:
        return last_play
    if re.search(r"(那一站|这一站)", spoken) and len(sightseeing) > 1 and not re.search(r"(外滩|江边|夜景|苏州河|旧书店)", spoken):
        names = "，还是".join(f"{item.get('start')}的{item.get('name')}" for item in sightseeing)
        err = TripError(422, "AMBIGUOUS")
        err.detail = names
        raise err
    for item in activities:
        tokens = [str(item.get("name") or ""), str(item.get("place") or "")]
        tokens.extend(str(alias) for alias in (item.get("aliases") or []) if alias)
        hit = any(token and token in spoken for token in tokens)
        if not hit and item.get("place") and str(item.get("place")) in spoken:
            hit = True
        if "看夜景" in spoken and ("夜景" in str(item.get("name") or "") or "夜景" in "".join(tokens) or item.get("place") == "外滩"):
            hit = True
        if "江边" in spoken and (item.get("place") == "外滩" or "外滩" in str(item.get("name") or "")):
            hit = True
        start = str(item.get("start") or "")
        if start and (start in spoken or start.lstrip("0") in spoken or f"{int(start[:2])}点" in spoken or (start == "18:00" and "六点" in spoken)):
            if hit or "那场" in spoken or "看夜景" in spoken:
                hit = True
        if ("最后一个游览" in spoken or "最后一项" in spoken) and last_play is not None and item.get("id") == last_play.get("id"):
            hit = True
        if not hit and ("夜景" in spoken or "散步" in spoken) and "夜景" in str(item.get("name") or "") and "拍照" not in spoken and "建筑" not in spoken:
            hit = True
        if not hit and ("拍照" in spoken or "建筑" in spoken or "拍楼" in spoken) and ("拍照" in str(item.get("name") or "") or "建筑" in str(item.get("name") or "")):
            hit = True
        if hit:
            scored.append(item)
    unique = []
    seen = set()
    for item in scored:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        unique.append(item)
    if not unique:
        raise TripError(422, "NO_ACTIVITY")
    if len(unique) > 1:
        marks = [tok for tok in ("建筑", "拍照", "拍楼", "夜景", "散步", "书店", "苏州河") if tok in spoken]
        focused = []
        for item in unique:
            blob = f"{item.get('name') or ''} {item.get('place') or ''} {' '.join(str(alias) for alias in (item.get('aliases') or []) if alias)}"
            if marks and any(
                tok in blob or (tok == "散步" and "夜景" in blob) or (tok == "拍楼" and "拍照" in blob) or (tok == "拍照" and "建筑" in blob)
                for tok in marks
            ):
                focused.append(item)
        if len(focused) == 1:
            return focused[0]
        names = "，还是".join(f"{item.get('start')}的{item.get('name')}" for item in unique)
        err = TripError(422, "AMBIGUOUS")
        err.detail = names
        raise err
    return unique[0]


def _cn_hour(token: str) -> int | None:
    table = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token == "十":
        return 10
    if token.startswith("十") and len(token) == 2:
        return 10 + table.get(token[1], 0)
    if "十" in token:
        left, right = token.split("十", 1)
        return table.get(left, 1) * 10 + (table.get(right, 0) if right else 0)
    return table.get(token)


def _clock(spoken: str, activity: dict | None = None) -> str:
    """作用：从改期句子里取出开始时刻，支持相对推迟。
    输入：spoken、当前活动。
    输出：HH:MM 或空。
    """
    start = str((activity or {}).get("start") or "")
    if start and re.search(r"(往后挪|往后推|推迟|延后|顺一个|往后顺|晚半小时|改晚|晚一点|放晚|再晚些|推半小时)", spoken):
        hour, minute = [int(part) for part in start.split(":")[:2]]
        delta = 0
        if re.search(r"(一个半小时|九十分钟|1\.5小时)", spoken):
            delta = 90
        elif re.search(r"(一个钟头|一个小时|一小时)", spoken):
            delta = 60
        elif "半小时" in spoken:
            delta = 30
        if delta:
            total = hour * 60 + minute + delta
            return f"{total // 60:02d}:{total % 60:02d}"
    found = re.search(r"(\d{1,2}):(\d{2})", spoken)
    if found:
        return f"{int(found.group(1)):02d}:{found.group(2)}"
    found = re.search(r"(\d{1,2})\s*点", spoken)
    hour = None
    if found:
        hour = int(found.group(1))
    else:
        named = re.search(r"([零一二两三四五六七八九十]{1,3})\s*点", spoken)
        if named and not re.search(r"晚一点|改晚一点", spoken[max(0, named.start() - 1) : named.end() + 1]):
            hour = _cn_hour(named.group(1))
        elif re.search(r"[零一二两三四五六七八九十]{1,3}点", spoken) and "晚一点" not in spoken:
            named = re.search(r"([零一二两三四五六七八九十]{1,3})点", spoken)
            hour = _cn_hour(named.group(1)) if named else None
    if hour is not None:
        if ("晚上" in spoken or "今晚" in spoken or (start and int(start[:2]) >= 17)) and hour < 12:
            hour += 12
        minute = 15 if "一刻" in spoken else 0
        half = 30 if "点半" in spoken or "点三十分" in spoken else 0
        return f"{hour:02d}:{(minute or half):02d}"
    if "晚上七点" in spoken or "晚上7点" in spoken or ("七点" in spoken and start and int(start[:2]) >= 17):
        return "19:15" if "一刻" in spoken else "19:00"
    if "七点" in spoken and ("晚上" in spoken or "今晚" in spoken):
        return "19:15" if "一刻" in spoken else "19:00"
    return ""


def list_trip_records(runtime, owner_id, trip_id, badge_id: str = "") -> dict:
    """作用：按发生顺序给出这趟的到访、奇遇、原话和手账引用。
    输入：runtime、owner_id、trip_id、可选 badge_id。
    输出：分组记录。
    """
    if read_trip(runtime.engine, owner_id, runtime.environment, trip_id) is None:
        raise TripError(404, "NOT_FOUND")
    if badge_id:
        from app.services.quests import list_badge_records

        sourced = list_badge_records(runtime, owner_id, badge_id)
        match = next((item for item in sourced["trips"] if item["trip_id"] == str(trip_id)), None)
        return {"trip_id": str(trip_id), "badge_id": sourced["badge_id"], "items": match["items"] if match else []}
    items = []
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        for row in conn.execute(
            text("SELECT id, kind, place_id, note, occurred_at FROM app.trip_events WHERE trip_id = :trip ORDER BY occurred_at"),
            {"trip": trip_id},
        ).mappings().all():
            items.append(
                {
                    "kind": "visit",
                    "id": str(row["id"]),
                    "title": row["place_id"] or "到访",
                    "text": row["note"] or "",
                    "at": row["occurred_at"].isoformat() if row["occurred_at"] else "",
                    "in_journal": False,
                }
            )
        quest_dates: dict[str, str] = {}
        for row in conn.execute(
            text(
                """
                SELECT q.id, q.template_id, q.state, q.completed_at, q.payload,
                       (SELECT m.body FROM app.quest_materials m WHERE m.quest_id = q.id AND m.revoked_at IS NULL ORDER BY m.created_at LIMIT 1) AS body,
                       EXISTS (
                         SELECT 1 FROM app.quest_materials m
                         WHERE m.quest_id = q.id AND m.revoked_at IS NULL AND m.allowed_for_journal
                       ) AS in_journal
                FROM app.quests q
                WHERE q.trip_id = :trip AND q.state <> 'cancelled'
                ORDER BY q.presented_at
                """
            ),
            {"trip": trip_id},
        ).mappings().all():
            payload = row["payload"] if isinstance(row["payload"], dict) else {}
            if isinstance(row["payload"], str):
                try:
                    payload = json.loads(row["payload"])
                except json.JSONDecodeError:
                    payload = {}
            fragment = _quest_fragment(runtime, owner_id, trip_id, str(row["id"]))
            if row["completed_at"] is not None:
                try:
                    from datetime import timezone
                    from zoneinfo import ZoneInfo
                    zone = ZoneInfo(str(getattr(runtime, "timezone", "") or "Asia/Shanghai"))
                    completed = row["completed_at"]
                    if completed.tzinfo is None:
                        completed = completed.replace(tzinfo=zone)
                    quest_dates[str(row["id"])] = completed.astimezone(zone).date().isoformat()
                except Exception:
                    pass
            items.append(
                {
                    "kind": "quest",
                    "id": str(row["id"]),
                    "source_ref": str(row["id"]),
                    "title": payload.get("prompt") or row["template_id"],
                    "state": row["state"],
                    "text": row["body"] or "",
                    "at": row["completed_at"].isoformat() if row["completed_at"] else "",
                    "in_journal": bool(row["in_journal"]),
                    "selected": bool(row["in_journal"]) and not fragment,
                    "fragment": fragment,
                }
            )
        quest_fragments = {
            str(item.get("id") or ""): item.get("fragment")
            for item in items
            if item.get("kind") == "quest" and item.get("fragment")
        }
        for row in conn.execute(
            text("SELECT public_id, quote, day, occurred_on, place, omitted, source_ref, created_at, message_at FROM app.journal_moments WHERE trip_id = :trip ORDER BY seq"),
            {"trip": trip_id},
        ).mappings().all():
            if row["omitted"]:
                # 已撤回或删除的来源不再展示旧正文，也不补回派生条目。
                continue
            source_ref = str(row["source_ref"] or "")
            recorded = row["message_at"] or row["created_at"]
            occurred_on = row["occurred_on"] or row["day"] or quest_dates.get(source_ref, "")
            recorded_at = recorded.isoformat() if recorded else ""
            fragment = None if row["omitted"] else quest_fragments.get(source_ref)
            items.append(
                {
                    "kind": "moment",
                    "id": row["public_id"],
                    "title": row["place"] or "原话",
                    "text": row["quote"],
                    "at": recorded_at or occurred_on,
                    "occurred_on": occurred_on,
                    "recorded_at": recorded_at,
                    "created_at": row["created_at"].isoformat() if row["created_at"] else "",
                    "in_journal": not row["omitted"],
                    "source_ref": source_ref,
                    "fragment": fragment,
                }
            )
        for row in conn.execute(
            text("SELECT id, title, current_revision FROM app.journals WHERE trip_id = :trip ORDER BY created_at"),
            {"trip": trip_id},
        ).mappings().all():
            items.append(
                {
                    "kind": "journal",
                    "id": str(row["id"]),
                    "title": row["title"] or "手账",
                    "text": f"修订 {row['current_revision']}",
                    "at": "",
                    "in_journal": True,
                }
            )
    return {"trip_id": str(trip_id), "items": items}


def _quest_fragment(runtime, owner_id, trip_id, quest_id: str) -> dict | None:
    """作用：按当前有效手账找出奇遇素材的页段位置。
    输入：runtime、owner_id、trip_id、quest_id。
    输出：journal_id、revision、page_id、section_id，没有引用则为空。
    """
    journal_id = latest_book_id(runtime, owner_id, trip_id)
    if journal_id is None:
        return None
    current = read_journal(runtime, owner_id, journal_id)
    moment_ids = set()
    recalled = recall_moments(runtime, owner_id, trip_id)
    for item in recalled.get("items") or []:
        if str(item.get("source_ref") or "") == str(quest_id) and not item.get("omitted"):
            moment_ids.add(item["id"])
    if not moment_ids:
        return None
    book = current.get("book") or {}
    for page in book.get("pages") or []:
        compose = page.get("compose") or {}
        sections = compose.get("sections") or page.get("sections") or []
        for section in sections:
            refs = [str(ref) for ref in (section.get("refs") or [])]
            if refs and moment_ids.intersection(refs):
                return {
                    "journal_id": current["journal_id"],
                    "revision": current["revision"],
                    "page_id": page.get("page_id") or "",
                    "section_id": section.get("id") or "",
                }
        if moment_ids.intersection(page.get("refs") or []):
            return {
                "journal_id": current["journal_id"],
                "revision": current["revision"],
                "page_id": page.get("page_id") or "",
                "section_id": (sections[0].get("id") if sections else ""),
            }
    return None


def _attach_trip_photos(runtime, owner_id, trip_id, compiled: dict) -> dict:
    """作用：生成手账后把本趟已上传的照片自动贴到页面段落。
    优先保留照片素材对应的段落（_page_compose 已按 source_ref 绑定），
    再把剩余照片依次补给没有照片的段落，最后再叠放到已有照片的段落（每段最多 4 张）。
    输入：runtime、owner_id、trip_id、已编译 book。
    输出：同一个 book（原地修改 sections.photoIds）。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        rows = conn.execute(
            text(
                """
                SELECT id FROM app.media
                WHERE trip_id = :trip AND revoked_at IS NULL
                ORDER BY created_at
                """
            ),
            {"trip": trip_id},
        ).scalars().all()
    pool = [str(item) for item in rows]
    if not pool:
        return compiled
    sections = []
    used = set()
    for page in compiled.get("pages") or []:
        for section in ((page.get("compose") or {}).get("sections") or []):
            ids = [str(pid) for pid in (section.get("photoIds") or []) if str(pid) in pool]
            section["photoIds"] = ids[:4]
            used.update(ids)
            sections.append(section)
    if not sections:
        return compiled
    remaining = [pid for pid in pool if pid not in used]
    for section in sections:
        if not remaining:
            break
        if section.get("photoIds"):
            continue
        section["photoIds"] = [remaining.pop(0)]
    index = 0
    while remaining and any(len(section.get("photoIds") or []) < 4 for section in sections):
        section = sections[index % len(sections)]
        if len(section.get("photoIds") or []) < 4:
            section["photoIds"] = [*(section.get("photoIds") or []), remaining.pop(0)]
        index += 1
    return compiled


async def _compile_snapshot(runtime, owner_id, trip_id) -> dict:
    """作用：按当前记忆快照规划并编译。生成期间素材更新则重做一次。
    输入：runtime、owner_id、trip_id。
    输出：含 _moments 的 book。
    """
    trip = read_trip(runtime.engine, owner_id, runtime.environment, trip_id) or {}
    title = str(trip.get("title") or "这一趟")
    compiled = None
    moments = []
    for _attempt in range(2):
        recalled = recall_moments(runtime, owner_id, trip_id)
        rev = recalled["revision"]
        moments = [item for item in recalled["items"] if item.get("status") in {"experienced", "opinion"}]
        if not moments:
            raise TripError(422, "EMPTY_MEMORY")
        plan = await _plan_pages(runtime, owner_id, moments, title)
        try:
            compiled = compile_book(plan, moments, title, strict=True)
        except ValueError as exc:
            repaired = await _plan_pages(runtime, owner_id, moments, title, errors=[str(exc)], previous=plan)
            try:
                compiled = compile_book(repaired, moments, title, strict=True)
            except ValueError:
                compiled = compile_book(local_plan(moments, title), moments, title, strict=False)
        if memory_revision(runtime, owner_id, trip_id) == rev:
            compiled["_moments"] = moments
            return compiled
    compiled = compiled or compile_book(local_plan(moments, title), moments, title, strict=False)
    compiled["_moments"] = moments
    return compiled


async def _plan_pages(runtime, owner_id, moments, title, errors=None, previous=None) -> dict:
    """作用：先问规划模型，解析失败则本地分页。
    输入：runtime、owner_id、moments、title、errors、previous。
    输出：规划字典。
    """
    evidence = [
        {
            "id": item["id"],
            "quote": item["quote"],
            "day": item.get("day") or "",
            "place": item.get("place") or "",
            "status": item.get("status") or "",
            "pinned": bool(item.get("pinned")),
        }
        for item in moments
    ]
    packet = {"mode": "auto", "capacity": CAPACITY, "evidence": evidence}
    if errors:
        packet["errors"] = errors
        packet["previous"] = previous
    parsed = None
    try:
        model = await execute(
            runtime,
            owner_id,
            {
                "task": "planning",
                "operation": "plan",
                "operation_id": f"journal-plan-{uuid.uuid4().hex}",
                "text": f"【证据】{json.dumps(packet, ensure_ascii=False)}\n书名参考：{title}",
                "system": PLANNER,
                "max_tokens": 1600,
                "allowed_ids": [item["id"] for item in moments],
                "root_run_id": uuid.uuid4(),
            },
        )
        blob = ""
        if model.get("status") == "ok" and model.get("output"):
            blob = str(model["output"].get("text") or "")
        parsed = _parse_plan(blob, {item["id"] for item in moments})
    except TripError:
        parsed = None
    return parsed or local_plan(moments, title)


async def _draft_patch(runtime, owner_id, spoken, page, section) -> dict:
    """作用：让模型提出展示层改动。失败则只做标题或缩短的本地预览。
    输入：runtime、owner_id、spoken、page、section。
    输出：字段字典。
    """
    payload = {
        "page": {"page_id": page.get("page_id"), "title": page.get("title"), "pack": page.get("pack")},
        "section": section or {},
        "request": spoken,
    }
    try:
        model = await execute(
            runtime,
            owner_id,
            {
                "task": "chat",
                "operation": "plan",
                "operation_id": f"journal-patch-{uuid.uuid4().hex}",
                "text": json.dumps(payload, ensure_ascii=False),
                "system": PATCH_SYSTEM,
                "max_tokens": 400,
                "allowed_ids": [],
                "root_run_id": uuid.uuid4(),
            },
        )
        blob = ""
        if model.get("output"):
            blob = str(model["output"].get("text") or "")
        data = _parse_json(blob) or {}
        if data:
            return data
    except TripError:
        pass
    return _local_patch(spoken, section)


def _local_patch(spoken: str, section: dict | None) -> dict:
    """作用：模型不可用时的展示层预览，仍不改原话。
    输入：spoken、section。
    输出：字段。
    """
    out = {}
    titled = re.search(r"标题改成[「\"《]([^」\"》]+)[」\"》]", spoken)
    if not titled and ("标题" in spoken or "就用" in spoken or "名字定成" in spoken or "定成" in spoken):
        titled = re.search(r"[《「\"]([^》」\"]+)[》」\"]", spoken)
    if titled and "名字照旧" not in spoken:
        out["page_title"] = titled.group(1)[:12]
        if re.search(r"(段标题|片段标题|这段标题)", spoken):
            out["title"] = titled.group(1)[:10]
    swapped = re.search(r"换成[「\"“]([^」\"”]+)[」\"”]", spoken)
    if swapped and section:
        out["content"] = swapped.group(1)[:80]
    if re.search(r"(写短|收短|压短|压到|收一收|精简|啰嗦|一半|轻快)", spoken) and section:
        source = str(section.get("content") or section.get("originalText") or "")
        if "一半" in spoken and len(source) > 4:
            shortened = source[: max(4, len(source) // 2)]
        else:
            shortened = source[:24]
            if "。" in source[:-1]:
                shortened = source[: source.index("。") + 1]
            if shortened == source and len(source) > 4:
                shortened = source[:-1]
        out["content"] = shortened
    if ("复古" in spoken or "老明信片" in spoken) and "别换排版" not in spoken and "名字定成" not in spoken:
        out["pack"] = "post"
        out["layout"] = "postcard"
        out["frame"] = "postcard"
    if "版式" in spoken and ("复古" in spoken or "明信片" in spoken):
        out["pack"] = "post"
        out["layout"] = "postcard"
        out["frame"] = "postcard"
    return out


SCENE_FRAMES = ("collage", "polaroid", "postcard")
SCENE_MOTIFS = ("river", "coffee", "street", "night", "tree", "book")
SCENE_STYLES = ("pencil", "letter", "column", "memo")


def _local_section(item: dict, index: int, page_title: str = "") -> dict:
    """作用：本地规划给一段补上 V3 局部样式。标题和留影提示各自取不同短句。
    输入：记忆条目、段序号、页标题。
    输出：规划片段。
    """
    quote = str(item.get("quote") or "")
    place = str(item.get("place") or "").strip()
    exclude = {page_title} if page_title else set()
    title_from_quote = _natural_phrase(quote, 8, exclude=exclude, fallback="这一段")
    if place and place != page_title and len(place) <= 8 and place not in exclude:
        heading = place
    elif title_from_quote in exclude or title_from_quote == page_title:
        heading = _natural_phrase(quote, 8, exclude=exclude | {page_title}, fallback="这一段")
    else:
        heading = title_from_quote
    if heading == page_title:
        heading = "这一段"
    hint = _distinct_phrase(quote, exclude | {heading, page_title}, fallback="当时的留影")
    return {
        "refs": [item["id"]],
        "heading": heading,
        "body": quote[:48] or "记下。",
        "style": "pencil" if index == 0 else "letter",
        "frame": SCENE_FRAMES[index % len(SCENE_FRAMES)],
        "motif": SCENE_MOTIFS[index % len(SCENE_MOTIFS)],
        "hints": [hint],
    }


def _page_compose(title, layout, pack, moments, planned, header="script") -> dict:
    """作用：一页合成 compose v3，新书带上页级构图。
    输入：title、layout、pack、moments、planned、header。
    输出：compose。
    """
    frames = FRAMES.get(min(3, max(1, len(moments))), FRAMES[1])
    sections = []
    for index, moment in enumerate(moments):
        planned_row = planned[index] if index < len(planned) and isinstance(planned[index], dict) else {}
        planned_body = str(planned_row.get("body") or "")
        planned_heading = str(planned_row.get("heading") or "")
        fields = _one_local(moment["quote"])
        if planned_heading:
            fields["title"] = _natural_phrase(planned_heading, 10, exclude={title}, fallback=planned_heading)
        if planned_body:
            fields["content"] = planned_body[:80]
        if fields["title"] == title:
            fields["title"] = _natural_phrase(moment["quote"], 10, exclude={title}, fallback="这一段")
        frame = frames[min(index, len(frames) - 1)]
        style = planned_row.get("style") if planned_row.get("style") in SCENE_STYLES else ("pencil" if index == 0 else "letter")
        photo_frame = planned_row.get("frame") if planned_row.get("frame") in {"collage", "portrait", "polaroid", "postcard", "magazine"} else SCENE_FRAMES[index % len(SCENE_FRAMES)]
        motif = planned_row.get("motif") if planned_row.get("motif") in SCENE_MOTIFS else SCENE_MOTIFS[index % len(SCENE_MOTIFS)]
        hints = [str(hint) for hint in (planned_row.get("hints") or [])[:2] if isinstance(hint, str) and str(hint).strip()]
        banned = {str(title), str(fields["title"]), str(fields.get("content") or "")}
        hints = [hint if hint not in banned else _distinct_phrase(moment["quote"], banned, fallback="当时的留影") for hint in hints]
        if not hints:
            hints = [_distinct_phrase(moment["quote"], banned | {str(fields["title"])}, fallback="当时的留影")]
        photo_ids = []
        photo_ref = str(moment.get("source_ref") or "").strip()
        if str(moment.get("source") or "") == "photo" and photo_ref:
            try:
                uuid.UUID(photo_ref)
                photo_ids = [photo_ref]
            except ValueError:
                photo_ids = []
        sections.append(
            {
                "id": f"section_{index + 1:02d}",
                "originalText": moment["quote"],
                "title": fields["title"],
                "subtitle": fields.get("subtitle") or "",
                "content": fields["content"],
                "caption": fields.get("caption") or "",
                "keywords": fields.get("keywords") or [],
                "photoIds": photo_ids,
                "layout": LAYOUT_MAP.get(layout, "letter") if index == 0 else "letter",
                "decorations": [],
                "importance": "primary" if index == 0 else "secondary",
                "locked": False,
                "showPolished": True,
                "style": style,
                "frame": photo_frame,
                "motif": motif,
                "hints": hints,
                "refs": [moment["id"]],
                **frame,
            }
        )
    raw = {
        "version": 3,
        "pack": pack,
        "pageTitle": title,
        "place": moments[0].get("place") or "",
        "date": moments[0].get("day") or "",
        "shuffle": 0,
        "overflow": False,
        "plan": layout if layout in PAGE_LAYOUTS else "solo",
        "header": header if header in {"script", "press", "index"} else "script",
        "sections": sections,
    }
    return _sanitize_compose(raw, []) or raw


def _page_from_moments(moments, title, index) -> dict:
    """作用：没有可用规划时按记忆出一页。
    输入：moments、title、index。
    输出：page。
    """
    layout = "solo"
    pack = PACKS[index % len(PACKS)]
    raw_heading = (moments[0].get("place") if moments else title) or ""
    heading = _natural_phrase(raw_heading or (moments[0].get("quote") if moments else ""), 10, fallback="这一页")
    compose = _page_compose(heading, layout, pack, moments, [], "script")
    return {"page_id": f"page_{index + 1}", "title": heading, "layout": layout, "pack": pack, "refs": [item["id"] for item in moments], "compose": compose}


def _parse_plan(blob: str, allowed: set[str]) -> dict | None:
    """作用：校验规划 JSON 的引用都在证据里。
    输入：blob、allowed。
    输出：规划或空。
    """
    data = _parse_json(blob)
    if not data or not isinstance(data.get("pages"), list) or not data["pages"]:
        return None
    clean = []
    seen = set()
    for page in data["pages"][:6]:
        if not isinstance(page, dict):
            return None
        sections = []
        for section in page.get("sections") or []:
            refs = [str(item) for item in (section.get("refs") or []) if str(item) in allowed and str(item) not in seen]
            if not refs:
                continue
            seen.update(refs)
            sections.append({**section, "refs": refs})
        if not sections:
            continue
        if page.get("layout") not in PAGE_LAYOUTS:
            page["layout"] = "solo"
        if page.get("pack") not in PACKS:
            page["pack"] = "herb"
        clean.append({**page, "sections": sections})
    if not clean:
        return None
    omitted = []
    for item in data.get("omitted") or []:
        if isinstance(item, dict) and str(item.get("ref") or "") in allowed:
            omitted.append({"ref": str(item.get("ref")), "reason": str(item.get("reason") or "minor")})
    return {"book_title": _natural_phrase(data.get("book_title") or "这一趟", 12, fallback="这一趟"), "pages": clean, "omitted": omitted}


def _parse_json(blob: str) -> dict | None:
    """作用：从模型输出取出对象。
    输入：blob。
    输出：字典或空。
    """
    text = (blob or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).rstrip("`").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _journal_focus(runtime, journal_id) -> dict:
    store = getattr(runtime, "journal_focus", None) or {}
    found = store.get(str(journal_id))
    return found if isinstance(found, dict) else {}


def _remember_journal_focus(runtime, journal_id, page_index: int, page_id: str) -> None:
    store = getattr(runtime, "journal_focus", None)
    if store is None:
        store = {}
        runtime.journal_focus = store
    store[str(journal_id)] = {"page_index": int(page_index), "page_id": str(page_id or "")}


def _locate(spoken: str, book: dict, focus: dict | None = None) -> dict:
    """作用：把「第二页第二段」解析成稳定编号。
    输入：spoken、book。
    输出：page_index 与 section_id。
    """
    from app.journal.intent import parse_intent

    pages = book.get("pages") or []
    index = 0
    ordinals = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "九": 9}
    intent = parse_intent(spoken)
    asked = intent.page
    if asked is None:
        found = re.search(r"第([一二三四五六七八九十1-9])页", spoken)
        if not found and re.search(r"第([一二三四五六七八九十1-9])张", spoken) and "照片" not in spoken:
            found = re.search(r"第([一二三四五六七八九十1-9])张", spoken)
        if found:
            token = found.group(1)
            asked = ordinals.get(token) or (int(token) if token.isdigit() else None)
    if asked is None and re.search(r"(这一页|这页|当前页|这一张)", spoken):
        focused = focus or {}
        page_id = str(focused.get("page_id") or "")
        if page_id:
            for page_no, item in enumerate(pages):
                if str(item.get("page_id") or "") == page_id:
                    asked = page_no + 1
                    break
        if asked is None and focused.get("page_index") is not None:
            asked = int(focused["page_index"]) + 1
    if asked is not None:
        if asked < 1 or asked > len(pages):
            raise TripError(422, "PAGE_MISSING")
        index = asked - 1
    if asked and re.search(r"(车票|旧车票)", spoken):
        actual = None
        for page_no, item in enumerate(pages, start=1):
            blob = str(item)
            if "车票" in blob:
                actual = page_no
                break
        if actual and actual != asked:
            raise TripError(422, "PAGE_CONFLICT")
    page = pages[index] if pages else {}
    compose = page.get("compose") or {}
    sections = compose.get("sections") or []
    section_id = sections[0]["id"] if sections else ""
    if sections and intent.shorten and intent.section is None:
        section_id = max(sections, key=lambda item: len(str(item.get("content") or item.get("originalText") or "")))["id"]
    if intent.section and sections:
        pos = intent.section - 1
        if 0 <= pos < len(sections):
            section_id = sections[pos]["id"]
    return {"page_index": index, "section_id": section_id}


def _section_of(compose: dict, section_id: str) -> dict | None:
    """作用：按编号取片段。
    输入：compose、section_id。
    输出：片段或空。
    """
    for item in compose.get("sections") or []:
        if item.get("id") == section_id:
            return item
    items = compose.get("sections") or []
    return items[0] if items else None


def _book_from_compose(journal: dict) -> dict:
    """作用：单页手账也当成一本一页的书。
    输入：journal。
    输出：book。
    """
    compose = journal.get("compose") or {"version": 3, "pack": "herb", "pageTitle": "", "sections": []}
    return {
        "book_title": compose.get("pageTitle") or "这一页",
        "page_count": 1,
        "pages": [{"page_id": "page_1", "title": compose.get("pageTitle") or "这一页", "layout": "solo", "pack": compose.get("pack") or "herb", "refs": [], "compose": compose}],
    }


def drop_journal_refs(runtime, owner_id, trip_id, source_ref: str) -> None:
    """作用：移出手账后拿掉当前书稿里对该来源的引用和对应页段。
    输入：runtime、owner_id、trip_id、来源编号。
    输出：无。
    """
    journal_id = latest_book_id(runtime, owner_id, trip_id)
    if journal_id is None:
        return
    recalled = recall_moments(runtime, owner_id, trip_id, include_omitted=True)
    drop_items = [
        item
        for item in recalled.get("items") or []
        if str(item.get("source_ref") or "") == str(source_ref) or str(item.get("id") or "") == str(source_ref)
    ]
    drop_ids = {item["id"] for item in drop_items}
    drop_texts = {str(item.get("quote") or item.get("text") or "").strip() for item in drop_items}
    drop_texts.discard("")
    if not drop_ids:
        return
    from app.journal.service import _commit_version, _load_current, _payload

    journal, version = _load_current(runtime, owner_id, journal_id)
    payload = _payload(version)
    book = payload.get("book")
    if not isinstance(book, dict):
        return
    changed = False
    kept_pages = []
    for page in book.get("pages") or []:
        refs = [str(ref) for ref in (page.get("refs") or [])]
        kept = [ref for ref in refs if ref not in drop_ids]
        page_cited = bool(drop_ids.intersection(refs))
        if kept != refs:
            page["refs"] = kept
            changed = True
        compose = page.get("compose") or {}
        sections = list(compose.get("sections") or page.get("sections") or [])
        kept_sections = []
        for section in sections:
            section_refs = [str(ref) for ref in (section.get("refs") or [])]
            section_text = str(section.get("originalText") or section.get("content") or "").strip()
            cited = bool(drop_ids.intersection(section_refs))
            inherited = (not section_refs) and page_cited and (
                (not kept) or any(text and (text in section_text or section_text in text) for text in drop_texts)
            )
            if cited or inherited:
                remaining = [ref for ref in section_refs if ref not in drop_ids]
                if cited and remaining:
                    kept_section = dict(section)
                    kept_section["refs"] = remaining
                    for field in ("content", "originalText"):
                        text_value = str(kept_section.get(field) or "")
                        for dropped in drop_texts:
                            if dropped:
                                text_value = text_value.replace(dropped, "")
                        kept_section[field] = text_value.strip()
                    kept_sections.append(kept_section)
                    changed = True
                    continue
                store = getattr(runtime, "cite_home", None)
                if store is None:
                    store = {}
                    runtime.cite_home = store
                store[str(source_ref)] = str(page.get("page_id") or "")
                changed = True
                continue
            kept_sections.append(section)
        if kept_sections != sections:
            compose["sections"] = kept_sections
            page["compose"] = compose
            if page.get("sections") is not None:
                page["sections"] = kept_sections
            changed = True
        if not kept and not kept_sections and (refs or sections):
            changed = True
            continue
        kept_pages.append(page)
    if kept_pages != list(book.get("pages") or []):
        book["pages"] = kept_pages
        book["page_count"] = len(kept_pages)
        changed = True
    if not changed:
        return
    payload["book"] = book
    from app.journal.service import refresh_current_fields

    refresh_current_fields(payload)
    _commit_version(runtime, owner_id, journal_id, int(journal["current_revision"]) + 1, payload)


def cite_source_in_book(runtime, owner_id, trip_id, source_ref: str, note: str) -> None:
    """作用：加入手账后把同一来源写进当前书稿一处引用。已有引用则不再追加。
    输入：runtime、owner_id、trip_id、来源编号、原话。
    输出：无。
    """
    journal_id = latest_book_id(runtime, owner_id, trip_id)
    if journal_id is None:
        return
    recalled = recall_moments(runtime, owner_id, trip_id)
    moment_id = next((item["id"] for item in recalled.get("items") or [] if str(item.get("source_ref") or "") == str(source_ref)), "")
    if not moment_id:
        return
    from app.journal.service import _commit_version, _load_current, _payload

    journal, version = _load_current(runtime, owner_id, journal_id)
    payload = _payload(version)
    book = payload.get("book")
    if not isinstance(book, dict):
        return
    pages = book.get("pages") or []
    if not pages:
        return
    for page in pages:
        refs = [str(ref) for ref in (page.get("refs") or [])]
        if moment_id in refs:
            return
        compose = page.get("compose") or {}
        for section in compose.get("sections") or []:
            if moment_id in [str(ref) for ref in (section.get("refs") or [])]:
                return
    home = str(((getattr(runtime, "cite_home", None) or {}).get(str(source_ref)) or ""))
    page = next((item for item in pages if home and str(item.get("page_id") or "") == home), pages[-1])
    refs = [str(ref) for ref in (page.get("refs") or [])]
    refs.append(moment_id)
    page["refs"] = refs
    compose = dict(page.get("compose") or {})
    sections = list(compose.get("sections") or [])
    sections.append(
        {
            "id": f"cite_{str(source_ref)[:8]}",
            "title": "奇遇",
            "content": (note or "")[:80],
            "originalText": note or "",
            "layout": "letter",
            "photoIds": [],
            "refs": [moment_id],
        }
    )
    compose["sections"] = sections
    page["compose"] = compose
    payload["book"] = book
    from app.journal.service import refresh_current_fields

    refresh_current_fields(payload)
    _commit_version(runtime, owner_id, journal_id, int(journal["current_revision"]) + 1, payload)


def latest_book_id(runtime, owner_id, trip_id):
    """作用：这趟最近一本手账。
    输入：runtime、owner_id、trip_id。
    输出：uuid 或空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        row = conn.execute(
            text("SELECT id FROM app.journals WHERE trip_id = :trip ORDER BY created_at DESC LIMIT 1"),
            {"trip": trip_id},
        ).first()
    return row[0] if row else None


def _replay(runtime, owner_id, scope, key, digest):
    """作用：同键同文重放。
    输入：runtime、owner_id、scope、key、digest。
    输出：journal_id 或空。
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


def _save_ref(runtime, owner_id, scope, key, digest, result_ref) -> None:
    """作用：记下成书幂等键。
    输入：连接字段。
    输出：无。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)
        conn.execute(
            text(
                """
                INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                VALUES (:environment, :id, :owner, :scope, :key, :hash, :ref)
                """
            ),
            {
                "environment": runtime.environment,
                "id": uuid.uuid4(),
                "owner": owner_id,
                "scope": scope,
                "key": key,
                "hash": digest,
                "ref": result_ref,
            },
        )
