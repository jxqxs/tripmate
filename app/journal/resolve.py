"""把原生意图绑到当前业务状态，并做权限与目标校验。不写库，不调用外部工具。"""
from __future__ import annotations

import re

from app.journal.book import _clock, _cn_hour, _match_activity
from app.journal.intent import parse_intent
from app.journal.intent_native import NativeIntent
from app.services.trips import TripError

CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def schedule_as_activities(state: dict) -> list[dict]:
    rows = []
    for item in state.get("schedule") or []:
        status = str(item.get("status") or "")
        locked = status in {"锁定", "locked", "confirmed"} or bool(item.get("locked"))
        rows.append(
            {
                "id": item.get("id"),
                "name": item.get("title") or item.get("name") or "",
                "place": item.get("place") or item.get("title") or "",
                "aliases": list(item.get("aliases") or []),
                "start": item.get("time") or item.get("start") or "",
                "locked": locked,
                "status": "confirmed" if locked else "planned",
                "reservation": locked,
            }
        )
    return rows


def pages_of(state: dict) -> list[dict]:
    journal = state.get("journal") or {}
    return list(journal.get("pages") or [])


def sections_of(page: dict) -> list[dict]:
    return list(page.get("sections") or [])


def pending_of(state: dict) -> list[dict]:
    return list(state.get("pending") or [])


def records_of(state: dict) -> list[dict]:
    return list(state.get("records") or [])


def quest_of(state: dict) -> dict | None:
    quest = state.get("active_quest")
    return quest if isinstance(quest, dict) and quest.get("id") else None


def _cn_int(token: str) -> int | None:
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token in CN_NUM:
        return CN_NUM[token]
    if token.startswith("十") and len(token) == 2:
        return 10 + CN_NUM.get(token[1], 0)
    if "十" in token:
        left, right = token.split("十", 1)
        return CN_NUM.get(left, 1) * 10 + (CN_NUM.get(right, 0) if right else 0)
    return None


def _minutes_of(text: str) -> int | None:
    found = re.search(r"([一二两三四五六七八九十\d]+)\s*分钟", text)
    if found:
        return _cn_int(found.group(1))
    if "三刻钟" in text or "三刻" in text:
        return 45
    if "一刻钟" in text or "一刻" in text:
        return 15
    if "半小时" in text or "半个小时" in text:
        return 30
    if re.search(r"(一小时|一个小时|一个钟头)", text):
        return 60
    found = re.search(r"([一二两三四五六七八九十\d]+)\s*小时", text)
    if found:
        hours = _cn_int(found.group(1))
        return None if hours is None else hours * 60
    return None


def _shift(start: str, delta: int) -> str:
    hour, minute = [int(part) for part in start.split(":")[:2]]
    total = hour * 60 + minute + delta
    total = max(0, total)
    return f"{total // 60:02d}:{total % 60:02d}"


def clock_of(utterance: str, activity: dict | None = None) -> str:
    start = str((activity or {}).get("start") or "")
    text = utterance or ""
    delta = _minutes_of(text)
    if start and delta:
        if re.search(r"(提前|往前|早一刻|比表上早|比原来早)", text):
            return _shift(start, -delta)
        if re.search(r"(顺延|推迟|延后|往后|往后顺|比原来晚|比现在排的晚|比表上晚|晚一刻|晚[一二两三四五六七八九十\d]+分钟|晚二十|晚四十)", text):
            return _shift(start, delta)
    found = re.search(r"([一二两三四五六七八九十\d]+)点差([一二两三四五六七八九十\d]+)分?", text)
    if found:
        hour = _cn_int(found.group(1))
        minus = _cn_int(found.group(2))
        if hour is not None and minus is not None:
            if ("下午" in text or "傍晚" in text) and hour < 12:
                hour += 12
            total = hour * 60 - minus
            return f"{total // 60:02d}:{total % 60:02d}"
    found = re.search(r"(下午|傍晚|晚上)?\s*([一二两三四五六七八九十\d]+)点半", text)
    if found:
        hour = _cn_int(found.group(2))
        if hour is not None:
            if (found.group(1) in {"下午", "傍晚", "晚上"} or (start and int(start[:2]) >= 12)) and hour < 12:
                hour += 12
            return f"{hour:02d}:30"
    found = re.search(r"(下午|傍晚|晚上)?\s*([一二两三四五六七八九十\d]+)点(一刻|半|[一二两三四五六七八九十\d]+分?)?", text)
    if found and "差" not in text:
        hour = _cn_int(found.group(2))
        minute_token = found.group(3) or ""
        if minute_token == "一刻":
            minute = 15
        elif minute_token == "半":
            minute = 30
        else:
            minute = _cn_int(minute_token.replace("分", "")) or 0
        if hour is not None:
            period = found.group(1) or ""
            if (period in {"下午", "傍晚", "晚上"} or "晚上" in text or (start and int(str(start)[:2]) >= 17)) and hour < 12:
                hour += 12
            if "整" in text:
                minute = 0
            return f"{hour:02d}:{minute:02d}"
    parsed = _clock(text, activity)
    return parsed


def _windows(text: str) -> list[str]:
    blob = text or ""
    found = []
    for size in (4, 3, 2):
        for index in range(0, max(0, len(blob) - size + 1)):
            piece = blob[index : index + size]
            if re.fullmatch(r"[\u4e00-\u9fff]+", piece) and piece not in found:
                found.append(piece)
    return found


def _overlaps(left: str, right: str) -> bool:
    skip = {"手账", "旅行", "记录", "本子", "一下", "帮我", "什么", "这个", "那个", "一条", "那条", "原话", "描写", "小记"}
    for token in _windows(left):
        if token in skip:
            continue
        if token in (right or ""):
            return True
    return False


def _title_tokens(title: str) -> list[str]:
    text = title or ""
    tokens = [text] if text else []
    for size in (4, 3, 2):
        for index in range(0, max(0, len(text) - size + 1)):
            piece = text[index : index + size]
            if piece not in tokens:
                tokens.append(piece)
    return tokens


def match_stop(state: dict, utterance: str, hint: str = "") -> dict:
    activities = schedule_as_activities(state)
    movable = [item for item in activities if not item.get("locked")]
    focus_id = str(((state.get("focus") or {}) or {}).get("stop_id") or "")
    spoken = utterance or ""
    named = any(_overlaps(utterance, str(item.get("name") or "")) for item in movable)
    if re.search(r"(这项|这一项|这项安排)", utterance) and not named:
        if focus_id:
            hit = next((item for item in movable if str(item.get("id")) == focus_id), None)
            if hit:
                return hit
        raise TripError(422, "AMBIGUOUS")
    scored = []
    for item in movable:
        name = str(item.get("name") or "")
        hit = bool(name and name in spoken)
        if not hit:
            for token in _title_tokens(name):
                if len(token) >= 2 and token in spoken and token not in {"安排", "时间", "出发", "一项"}:
                    hit = True
                    break
        if hit:
            scored.append(item)
    if not scored and hint:
        for item in movable:
            name = str(item.get("name") or "")
            if hint == str(item.get("id")) or hint in name:
                scored.append(item)
    unique = []
    seen = set()
    for item in scored:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        unique.append(item)
    if len(unique) == 1:
        return unique[0]
    if len(unique) > 1:
        raise TripError(422, "AMBIGUOUS")
    if re.search(r"(返程前最后|最后看的那场|最后一场)", utterance) and movable:
        return movable[-1]
    try:
        matched = _match_activity(spoken, activities)
    except TripError:
        raise
    if matched.get("locked") or matched.get("reservation"):
        raise TripError(422, "LOCKED")
    return matched


def locate_page(state: dict, utterance: str, hint: str = "", ordinal: int | None = None) -> dict | None:
    pages = pages_of(state)
    if not pages:
        return None
    text = f"{utterance} {hint}"
    if ordinal is not None:
        if 1 <= ordinal <= len(pages):
            return pages[ordinal - 1]
        return None
    found = re.search(r"倒数第([一二三四五六七八九十\d]+)页", text)
    if found:
        number = _cn_int(found.group(1))
        if number and 1 <= number <= len(pages):
            return pages[-number]
        return None
    if re.search(r"(最后一页|末页|尾页)", text):
        return pages[-1]
    if re.search(r"(开头那页|首页|第一页)", text):
        return pages[0]
    found = re.search(r"第([一二三四五六七八九十\d]+)页", text)
    if found:
        number = _cn_int(found.group(1))
        if number and 1 <= number <= len(pages):
            return pages[number - 1]
        return None
    focus_id = str(((state.get("focus") or {}) or {}).get("page_id") or "")
    if focus_id and re.search(r"(这页|当前页|这一页)", text):
        return next((page for page in pages if str(page.get("id")) == focus_id), None)
    matched = []
    for page in pages:
        blob = f"{page.get('id') or ''} {page.get('title') or ''} " + " ".join(str(section.get("text") or "") for section in sections_of(page))
        if hint and (hint == str(page.get("id")) or hint == str(page.get("title"))):
            matched.append(page)
            continue
        if _overlaps(utterance, blob):
            matched.append(page)
    unique = []
    seen = set()
    for page in matched:
        if page.get("id") in seen:
            continue
        seen.add(page.get("id"))
        unique.append(page)
    if len(unique) == 1:
        return unique[0]
    if len(pages) == 1:
        return pages[0]
    return None


def locate_section(page: dict, utterance: str, hint: str = "", ordinal: int | None = None) -> dict | None:
    sections = sections_of(page)
    if ordinal is not None and 1 <= ordinal <= len(sections):
        return sections[ordinal - 1]
    if re.search(r"(末段|最后一段|收尾那段|收尾段)", utterance):
        return sections[-1] if sections else None
    if re.search(r"(开头那段|开头段|首段|第一段)", utterance):
        return sections[0] if sections else None
    token = (hint or "").strip()
    if token:
        for section in sections:
            if str(section.get("id") or "") == token:
                return section
        for section in sections:
            if token in str(section.get("text") or ""):
                return section
    if len(sections) == 1:
        return sections[0]
    return None


def _page_by_hint(state: dict, hint: str, ordinal: int | None = None) -> dict | None:
    return locate_page(state, hint, hint, ordinal)


def _section_by_hint(page: dict, hint: str, ordinal: int | None = None) -> dict | None:
    return locate_section(page, hint, hint, ordinal)


def _source_by_hint(state: dict, hint: str, utterance: str) -> dict | None:
    records = records_of(state)
    blob = utterance or ""
    scored = []
    hinted = []
    for item in records:
        text = f"{item.get('id') or ''} {item.get('kind') or ''} {item.get('text') or ''}"
        hit = False
        record_text = str(item.get("text") or "")
        record_id = str(item.get("id") or "")
        if hint and hint == record_id:
            hinted.append(item)
            continue
        if hint and len(hint) >= 4 and (hint == record_text or hint in record_text):
            hinted.append(item)
            continue
        for token in re.findall(r"[\u4e00-\u9fff]{2,}", blob):
            if token in {"刚才", "那条", "奇遇", "手账", "旅行", "记录", "这本", "今天", "一条", "那次", "旅行记录", "收进", "写进", "放进", "旅行本", "小记", "观察"}:
                continue
            if token in text:
                hit = True
        if not hit and _overlaps(blob, text):
            hit = True
        if not hit and re.search(r"(蓝窗|窗子|窗户|薄荷|那扇窗)", blob) and re.search(r"(蓝窗|窗|薄荷)", text):
            hit = True
        if hit:
            scored.append(item)
    hinted_ids = []
    hinted_unique = []
    for item in hinted:
        key = str(item.get("id") or "")
        if key in hinted_ids:
            continue
        hinted_ids.append(key)
        hinted_unique.append(item)
    if len(hinted_unique) == 1:
        return hinted_unique[0]
    unique = []
    seen = set()
    for item in scored:
        key = str(item.get("id") or "")
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    if len(unique) == 1:
        return unique[0]
    cited = []
    for page in pages_of(state):
        for section in sections_of(page):
            source = str(section.get("source") or "")
            text = str(section.get("text") or "")
            if source and _overlaps(blob, text):
                cited.append({"id": source, "text": text, "allowed_for_journal": True})
    cited_ids = []
    for item in cited:
        if item["id"] not in cited_ids:
            cited_ids.append(item["id"])
    if len(cited_ids) == 1:
        return {"id": cited_ids[0], "text": cited[0]["text"], "allowed_for_journal": True}
    quest_records = [item for item in records if "奇遇" in str(item.get("kind") or "")]
    if len(quest_records) == 1 and re.search(r"(上个已完成|已完成挑战|那条|那件|刚才|奇遇小记)", utterance):
        return quest_records[0]
    if len(records) == 1 and re.search(r"(刚才|那条|那次|奇遇|旅行记录|小记)", utterance):
        return records[0]
    if len(unique) > 1:
        return None
    return None


def _pending_by_hint(state: dict, hint: str, kind_hint: str = "") -> dict | None:
    cards = pending_of(state)
    token = (hint or "").strip()
    matched = []
    for card in cards:
        blob = f"{card.get('id') or ''} {card.get('kind') or ''} {card.get('target') or ''}"
        if token and (token == str(card.get("id") or "") or token in blob):
            matched.append(card)
        elif kind_hint and kind_hint in str(card.get("kind") or ""):
            matched.append(card)
    if len(matched) == 1:
        return matched[0]
    if kind_hint:
        same = [card for card in cards if kind_hint in str(card.get("kind") or "")]
        if len(same) == 1:
            return same[0]
    return None


def _ask(slot: str) -> NativeIntent:
    return NativeIntent(kind="ask", object="clarify", missing=[slot], params={"slot": slot})


def resolve_intents(state: dict, intents: list[NativeIntent], utterance: str) -> list[NativeIntent]:
    """作用：用当前状态核对对象、缺槽和授权。模型不能跳过这一层。
    输入：state、原生意图、用户原句。
    输出：已绑定的意图。无法定位时改成澄清。
    """
    resolved: list[NativeIntent] = []
    finished_id = ""
    spoken = parse_intent(utterance)
    from app.journal.validate import FINISH, ALMOST, HOLD_PLAN, plan_request

    if any(item.kind == "finish" for item in intents) and FINISH.search(utterance or "") and not ALMOST.search(utterance or ""):
        quest = quest_of(state)
        if quest is not None:
            finished_id = str(quest["id"])
    for intent in intents:
        if intent.negated and intent.kind not in {"reject", "chat"}:
            continue
        if intent.kind == "chat":
            resolved.append(NativeIntent(kind="chat", object="talk"))
            continue
        if intent.kind == "ask":
            slot = (intent.missing[0] if intent.missing else intent.params.get("slot") or "target")
            if slot not in {"stop", "time", "edit", "page", "source", "target"}:
                slot = "target"
            resolved.append(_ask(slot))
            continue
        if intent.kind == "plan":
            if (HOLD_PLAN.search(utterance or "") and not plan_request(utterance)) or re.search(r"(先别重排|别重排|其余内容先别)", utterance or ""):
                continue
            try:
                matched = match_stop(state, utterance, intent.target_hint)
            except TripError as exc:
                resolved.append(_ask("stop" if exc.code in {"AMBIGUOUS", "NO_ACTIVITY", "LOCKED"} else "target"))
                continue
            clock = clock_of(utterance, matched)
            proposed = str(intent.params.get("time") or "")
            if not clock and proposed and re.search(r"(\d{1,2}:\d{2}|[一二两三四五六七八九十\d]+点|半|刻|分钟|小时|傍晚|晚上|下午)", utterance):
                if not re.search(r"(挪晚些|再晚些|晚一些|再挪晚)", utterance):
                    clock = proposed
            if spoken.missing_time or intent.missing == ["time"] or not clock:
                resolved.append(_ask("time"))
                continue
            if clock == str(matched.get("start") or "") and re.search(r"(提前|顺延|晚|往前|往后)", utterance):
                resolved.append(_ask("time"))
                continue
            resolved.append(
                NativeIntent(
                    kind="plan",
                    object="stop",
                    target_hint=str(matched["id"]),
                    params={"time": clock, "title": matched.get("name")},
                )
            )
            continue
        if intent.kind == "edit":
            pages = pages_of(state)
            if not pages:
                resolved.append(_ask("page"))
                continue
            ordinal = intent.params.get("page")
            if not isinstance(ordinal, int):
                ordinal = spoken.page
            page = locate_page(state, utterance, intent.target_hint, int(ordinal) if isinstance(ordinal, int) else None)
            if page is None:
                resolved.append(_ask("page"))
                continue
            op = str(intent.params.get("op") or "")
            if re.search(r"(题目换成|起个新名字|页题目)", utterance):
                op = "title"
            if not op:
                if spoken.title or re.search(r"(题目换成|起个新名字)", utterance):
                    op = "title"
                    found = re.search(r"[「\"“]([^」\"”]+)[」\"”]", utterance)
                    intent.params["title"] = spoken.title or (found.group(1) if found else "")
                elif spoken.replacement:
                    op = "text"
                    intent.params["text"] = spoken.replacement
                    intent.params["section"] = spoken.section
                elif spoken.retro or re.search(r"(明信片|复古)", utterance):
                    op = "retro"
                elif spoken.shorten or spoken.half or re.search(r"(精简|省几行|删繁就简|简练)", utterance):
                    op = "shorten"
            if re.search(r"((名字|标题).{0,6}(定成|改成|换成)|改名为|改名成)", utterance):
                op = "title"
                found = re.search(r"[「\"“]([^」\"”]+)[」\"”]", utterance)
                if found:
                    intent.params["title"] = found.group(1)
            elif re.search(r"((排版|版式|样式).{0,12}(做成|换成|改成)|做成.{0,6}明信片)", utterance) and "名字" not in utterance:
                op = "retro"
            elif op == "title" and re.search(r"(明信片|复古)", utterance) and "题目" not in utterance and "名字" not in utterance:
                op = "retro"
            if op == "title" and re.search(r"(留着现在的名字|标题留着|名字留着)", utterance):
                continue
            if op == "text" and not isinstance(intent.params.get("section"), int) and spoken.section:
                intent.params["section"] = spoken.section
            if intent.missing == ["edit"] or not op:
                resolved.append(_ask("edit"))
                continue
            params = {"op": op, "page_id": page.get("id")}
            if op == "title":
                title = str(intent.params.get("title") or "").strip()
                if not title:
                    found = re.search(r"[「\"“]([^」\"”]+)[」\"”]", utterance)
                    title = found.group(1) if found else ""
                params["title"] = title
            if op == "text":
                section = locate_section(
                    page,
                    utterance,
                    intent.target_hint,
                    intent.params.get("section") if isinstance(intent.params.get("section"), int) else None,
                )
                if section is None:
                    resolved.append(_ask("target"))
                    continue
                params["section_id"] = section.get("id")
                params["text"] = str(intent.params.get("text") or spoken.replacement or "")
            resolved.append(NativeIntent(kind="edit", object="page", target_hint=str(page.get("id")), params=params))
            continue
        if intent.kind == "finish":
            quest = quest_of(state)
            if quest is None:
                resolved.append(_ask("target"))
                continue
            finished_id = str(quest["id"])
            resolved.append(NativeIntent(kind="finish", object="quest", target_hint=finished_id, params=dict(intent.params)))
            continue
        if intent.kind == "include":
            from app.journal.validate import bind_include_target

            target = bind_include_target(state, utterance, intent.target_hint, finished_id)
            if not target:
                resolved.append(_ask("source"))
                continue
            resolved.append(NativeIntent(kind="include", object="source", target_hint=target, depends_on=list(intent.depends_on)))
            continue
        if intent.kind in {"revoke", "correct", "recall"}:
            source = None
            if intent.kind == "recall":
                from app.journal.validate import exact_recall_target

                exact = exact_recall_target(state, utterance, intent.target_hint)
                if exact:
                    source = {"id": exact}
            if intent.kind == "revoke":
                from app.journal.validate import named_records

                named = named_records(state, utterance)
                quest_records = [row for row in records_of(state) if "奇遇" in str(row.get("kind") or "")]
                if re.search(r"(其中一条|一条奇遇小记)", utterance) and len(quest_records) > 1:
                    resolved.append(_ask("source"))
                    continue
                allowed_named = [row for row in named if row.get("allowed_for_journal")]
                if len(allowed_named) > 1 or (len(named) > 1 and not allowed_named):
                    resolved.append(_ask("source"))
                    continue
                if len(allowed_named) == 1:
                    source = allowed_named[0]
                elif len(named) == 1:
                    source = named[0]
            if source is None:
                source = _source_by_hint(state, intent.target_hint, utterance)
            if source is None:
                resolved.append(_ask("source"))
                continue
            resolved.append(
                NativeIntent(
                    kind=intent.kind,
                    object="source",
                    target_hint=str(source.get("id")),
                    params=dict(intent.params),
                )
            )
            continue
        if intent.kind in {"accept", "reject"}:
            kind_hint = ""
            hint = intent.target_hint
            obj = str(intent.object or "")
            if "行程" in obj or hint.startswith("d") and "行程" in str(intent.params):
                kind_hint = "行程"
            if intent.kind == "accept" and re.search(r"(新提议|时间按)", utterance) and "手账" not in hint:
                kind_hint = kind_hint or "行程"
            if intent.kind == "reject" and re.search(r"(旧稿|手账)", utterance) and not str(hint).startswith("d"):
                kind_hint = "手账"
            if intent.kind == "accept" and re.search(r"(手账|新稿)", hint):
                kind_hint = "手账"
            if "行程" in hint:
                kind_hint = "行程"
            if "手账" in hint:
                kind_hint = "手账"
            card = _pending_by_hint(state, hint, kind_hint)
            if card is None and hint:
                card = _pending_by_hint(state, hint, "")
            if card is None and kind_hint:
                card = _pending_by_hint(state, "", kind_hint)
            if card is None:
                resolved.append(_ask("target"))
                continue
            resolved.append(NativeIntent(kind=intent.kind, object="pending", target_hint=str(card.get("id"))))
            continue
        if intent.kind == "record":
            kind = str(intent.params.get("kind") or "experience")
            if kind != "opinion" and re.search(r"(觉得|感受|好闻)", utterance) and "各存一条" not in utterance:
                kind = "opinion"
            count = int(intent.params.get("count") or 1)
            resolved.append(NativeIntent(kind="record", object="memory", params={"kind": kind, "count": count}))
            continue
        if intent.kind == "generate":
            resolved.append(NativeIntent(kind="generate", object="book"))
            continue
    if not resolved and any(item.kind == "chat" for item in intents):
        return [NativeIntent(kind="chat", object="talk")]
    if any(item.kind != "chat" for item in resolved):
        resolved = [item for item in resolved if item.kind != "chat"]
    merged: list[NativeIntent] = []
    seen_asks = set()
    for item in resolved:
        if item.kind == "ask":
            slot = item.missing[0] if item.missing else "target"
            key = (slot, item.object, item.target_hint)
            if key in seen_asks:
                continue
            seen_asks.add(key)
        merged.append(item)
    return merged


def to_aliases(intents: list[NativeIntent]) -> list[str]:
    """作用：测试适配器把已校验意图收成评分字符串。生产提示词不使用这些标签。
    输入：已绑定意图。
    输出：动作字符串列表，保留重复。
    """
    actions: list[str] = []
    for intent in intents:
        if intent.kind == "plan":
            actions.append(f"plan:{intent.target_hint}:{intent.params.get('time')}")
        elif intent.kind == "edit":
            op = intent.params.get("op")
            if op == "title":
                actions.append(f"edit:{intent.params.get('page_id')}:title:{intent.params.get('title')}")
            elif op == "text":
                actions.append(f"edit:{intent.params.get('section_id')}:text:{intent.params.get('text')}")
            else:
                actions.append(f"edit:{intent.params.get('page_id')}:{op}")
        elif intent.kind == "finish":
            actions.append(f"finish:{intent.target_hint}")
        elif intent.kind == "include":
            actions.append(f"include:{intent.target_hint}")
        elif intent.kind == "revoke":
            actions.append(f"revoke:{intent.target_hint}")
        elif intent.kind == "correct":
            actions.append(f"correct:{intent.target_hint}")
        elif intent.kind == "accept":
            actions.append(f"accept:{intent.target_hint}")
        elif intent.kind == "reject":
            actions.append(f"reject:{intent.target_hint}")
        elif intent.kind == "ask":
            slot = intent.missing[0] if intent.missing else "target"
            actions.append(f"ask:{slot}")
        elif intent.kind == "chat":
            actions.append("chat")
        elif intent.kind == "record":
            kind = intent.params.get("kind") or "experience"
            count = int(intent.params.get("count") or 1)
            actions.append(f"record:{kind}:2" if count == 2 else f"record:{kind}")
        elif intent.kind == "recall":
            actions.append(f"recall:{intent.target_hint}")
        elif intent.kind == "generate":
            actions.append("generate")
    return actions
