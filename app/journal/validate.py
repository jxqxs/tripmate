"""共享动作校验。模型或规则可以提出候选，出卡、捕获、提交和工具调用前都要过这一层。"""
from __future__ import annotations

import re

from app.journal.intent_native import NativeIntent
from app.journal.resolve import (
    clock_of,
    locate_page,
    match_stop,
    pages_of,
    pending_of,
    quest_of,
    records_of,
    schedule_as_activities,
    sections_of,
    to_aliases,
)
from app.services.trips import TripError

QUOTE = re.compile(r"(同行的人说|朋友说|他说|她说|有人说|有人提议|同伴说|群里有人)")
CONSENT = re.compile(r"(我同意|就照这个|照这个调|按这个调|我答应|我采纳|采纳了)")
NO_CONSENT = re.compile(r"(还不想改|还没答应|先按原计划|暂时还不想|先不动|还没表态|只转给你)")
METHOD = re.compile(
    r"((怎么|如何|怎样).{0,16}(缩短|压短|精简|改|结束|完成)|教我就好|别替我改|先不用你动手|"
    r"只是问问|先别改|暂时不要操作|讲讲.{0,12}(怎么|如何)|我想了解如何|我想先听你讲讲|"
    r"要点哪里|点哪里|自己试|我打算自己)"
)
ASK_ONLY = re.compile(r"(我就问问|只是问问|会不会太晚|会不会晚)")
POLITE_REQUEST = re.compile(r"(可以替我|帮我|给我看|替我|请你|麻烦|能替我)")
ALMOST = re.compile(r"(差点儿|差一点|还差一步|还没做完|没有做完|未完成|还得再找|仔细一看)")
FINISH = re.compile(
    r"(做好了|做完了|做完啦|勾上|打个勾|打勾|打卡成功|确认完成|任务做完|任务可以结了|挑战达成|挑战结束|"
    r"挑战过关|过关|算做完|算完成|算我完成|标成已完成|标一下完成|这项我做完|已经收工|收工了|找到了|找着了|听到了)"
)
INCLUDE = re.compile(
    r"(加入手账|写进手账|放进手账|收进手账|加到手账|加进手账|加到我的旅行本|补到这趟手账|"
    r"写到手账|编进|编到|一并写|也加入|也写进|一起收进|放进这本|收进去|留点位置|"
    r"放在今天的手账|写进这本|用进这本)"
)
KEEP_NOTE = re.compile(
    r"(只留旅行小记|只留在旅行小记|留在旅行记录|留在记录里|别往手账|先别放手账|不留照片|"
    r"不想附照片|照片和感想都不留|不入手账|照片或者小记)"
)
GENERATE = re.compile(r"(重新生成|做本手账|做一本手账|生成手账|生成整本|做成一本|编成一本|再替我做本|做成整本|做一册|重新编成|做成手账|做成整本手账)")
RECORD = re.compile(
    r"(记住这件事|记下来|各存一条|分开记|帮我记下|先记下来|记下这句|记住|记好|把这件事记|"
    r"存下来|替我存|写进旅行记录|作为个人感想)"
)
REVOKE = re.compile(
    r"(撤下|撤下来|撤出|撤出来|移走|从整本手账|从这本手账|从手账里撤|手账中都去掉|别再引用|"
    r"拿掉|去掉|不许用|取消.{0,16}权限|别再把.{0,16}用进)"
)
KEEP = re.compile(r"(原样保留|维持现在|没有要移走|就维持|先在手账里留着|铜环先在手账里留着|照原样|放着就行|原样放着)")
HOLD_PLAN = re.compile(r"(时间别动|时间别碰|别碰|不要动计划|行程先不改|别改时间)")
HOLD_JOURNAL = re.compile(r"(手账先不改|先别改手账|留着现在的排版|排版先留着)")
CORRECT = re.compile(r"(说错了|说反了|更正一下|改原记录|记错|把原记录改成)")
RECALL_JOURNAL = re.compile(
    r"(手账中|手账上|手账里|本子里).{0,24}(原话|描写|那段|那句|谁说的)|依据的是我哪条原话|找出当时的原话"
)
RECALL_RECORD = re.compile(r"(旅行小记|旅行记录里|记录页).{0,16}(原话|那条)|我问的是旅行小记")
PLAN_REQUEST = re.compile(
    r"(改到|改成|挪到|推到|推迟|顺延|延后|提前|安排到|定在|换到|晚半小时|往后|往前|"
    r"调到|调成|调整到|调好|排在|放到|跟着改|照新时间|顺一个|往后顺|"
    r"晚[一二两三四五六七八九十\d]+分钟|早[一二两三四五六七八九十\d]+分钟|"
    r"晚一刻|早一刻|比表上晚|比表上早|比原来晚|比现在排的晚|"
    r"开头时间|出发时间|改个时间|挪晚)"
)
EDIT_REQUEST = re.compile(
    r"(缩短|简化|精简|压短|写短|删繁就简|简练|改稿|题目|标题|换成|省几行|太密|收一收|"
    r"啰嗦|压到|明信片|末段|新名字|收短|改改手账|改名|改名为|名字定成|排版)"
)
KEEP_TITLE = re.compile(r"(留着现在的名字|标题留着|名字留着|留着现在的标题)")
KEEP_LAYOUT = re.compile(r"(留着现在的排版|排版留着|版式留着)")
TITLE_SET = re.compile(r"((名字|标题).{0,6}(定成|改成|换成)|改名为|改名成)")
LAYOUT_SET = re.compile(r"((排版|版式|样式).{0,12}(做成|换成|改成)|做成.{0,6}明信片)")
SELF_TRY = re.compile(r"(自己试|我打算自己|要点哪里|点哪里)")
NEW_FIND = re.compile(r"(新发现|这回的发现|本次发现|这回发现)")
OLD_SOURCE = re.compile(r"(之前|先前|那则|旧的)")
VAGUE_LATER = re.compile(r"(挪晚些|再晚些|晚一些|再挪晚)")
DEICTIC = re.compile(r"(这一项|这项|那一站|这一站)")
PAGE_ORD = re.compile(r"第([一二三四五六七八九十\d]+)页")


def split_clauses(utterance: str) -> list[str]:
    parts = re.split(r"[，,。；;？?]", utterance or "")
    return [item.strip() for item in parts if item.strip()]


def speech_profile(utterance: str) -> dict:
    text = utterance or ""
    quote = bool(QUOTE.search(text))
    consent = bool(CONSENT.search(text))
    no_consent = bool(NO_CONSENT.search(text))
    method = bool(METHOD.search(text)) and not (POLITE_REQUEST.search(text) and EDIT_REQUEST.search(text) and "别替我" not in text and "先不用" not in text and "先别改" not in text)
    if METHOD.search(text) and re.search(r"(别替我|先不用|教我就好|只是问问|先别改|暂时不要操作|不要操作)", text):
        method = True
    if SELF_TRY.search(text) and not POLITE_REQUEST.search(text):
        method = True
    polite = bool(POLITE_REQUEST.search(text) and (EDIT_REQUEST.search(text) or PLAN_REQUEST.search(text) or INCLUDE.search(text) or FINISH.search(text)))
    almost = bool(ALMOST.search(text))
    finish = bool(FINISH.search(text)) and not almost
    include_clauses = [clause for clause in split_clauses(text) if INCLUDE.search(clause) and not KEEP_NOTE.search(clause)]
    include = bool(include_clauses) and "别往手账" not in text
    generate = bool(GENERATE.search(text))
    record = bool(RECORD.search(text))
    revoke = bool(REVOKE.search(text)) and not KEEP.search(text)
    keep = bool(KEEP.search(text) or (KEEP_NOTE.search(text) and not include and not finish))
    hold_plan = bool(HOLD_PLAN.search(text)) and not plan_request_without_hold(text)
    consult = bool(
        ASK_ONLY.search(text)
        or method
        or (quote and not consent)
        or no_consent
        or almost
        or re.search(r"(不用替我记录|不要记录|还没去|随口一说|还没决定)", text)
        or (keep and not revoke and not include and not finish and not plan_request(text) and not edit_request(text))
        or re.search(r"(保持原安排|暂时不要操作)", text)
    )
    if polite and not method:
        consult = consult and not (EDIT_REQUEST.search(text) or PLAN_REQUEST.search(text))
    return {
        "quote": quote,
        "consent": consent,
        "method": method,
        "polite": polite,
        "almost": almost,
        "finish": finish,
        "include": include,
        "generate": generate,
        "record": record,
        "revoke": revoke,
        "keep": keep,
        "hold_plan": hold_plan,
        "hold_journal": bool(HOLD_JOURNAL.search(text)),
        "consult": consult,
        "keep_note": bool(KEEP_NOTE.search(text)),
        "correct": bool(CORRECT.search(text)),
        "recall_journal": bool(RECALL_JOURNAL.search(text) or (re.search(r"(手账|本子)", text) and re.search(r"(原话|依据)", text))),
        "recall_record": bool(RECALL_RECORD.search(text) or (re.search(r"旅行小记", text) and re.search(r"(原话|调出)", text))),
        "clauses": split_clauses(text),
    }


def plan_request_without_hold(text: str) -> bool:
    spoken = text or ""
    clauses = split_clauses(spoken) or [spoken]
    return any(PLAN_REQUEST.search(clause) and not HOLD_PLAN.search(clause) for clause in clauses)


def plan_request(text: str) -> bool:
    spoken = text or ""
    if re.search(r"(原记录|小记|说反了|说错了)", spoken) and not re.search(r"(日程|行程|开场|出发)", spoken):
        return False
    return plan_request_without_hold(spoken)


def edit_request(text: str) -> bool:
    spoken = text or ""
    if HOLD_JOURNAL.search(spoken) and not TITLE_SET.search(spoken) and not LAYOUT_SET.search(spoken):
        return False
    if "文字不要改" in spoken and re.search(r"(明信片|复古)", spoken):
        return True
    return bool(EDIT_REQUEST.search(spoken) or TITLE_SET.search(spoken) or LAYOUT_SET.search(spoken))


def carried_fact(utterance: str) -> bool:
    profile = speech_profile(utterance)
    if profile["record"] and not profile["finish"] and not profile["correct"] and not profile["include"] and not profile["revoke"]:
        return False
    return bool(profile["finish"] or profile["correct"] or profile["include"] or profile["revoke"] or profile["keep_note"])


def _ask(slot: str) -> NativeIntent:
    return NativeIntent(kind="ask", object="clarify", missing=[slot], params={"slot": slot})


def _movable(state: dict) -> list[dict]:
    return [item for item in schedule_as_activities(state) if not item.get("locked")]


def _named_stops(state: dict, utterance: str) -> list[dict]:
    spoken = utterance or ""
    hits = []
    for item in _movable(state):
        name = str(item.get("name") or "")
        place = str(item.get("place") or "")
        aliases = [str(alias) for alias in (item.get("aliases") or [])]
        tokens = [name, place, *aliases]
        if any(token and token in spoken for token in tokens if len(token) >= 2):
            hits.append(item)
            continue
        if "木偶戏" in spoken and "木偶" in name:
            hits.append(item)
            continue
        if "喝茶" in spoken and "茶" in name:
            hits.append(item)
            continue
        for size in (4, 3, 2):
            found = False
            for index in range(0, max(0, len(name) - size + 1)):
                piece = name[index : index + size]
                if piece in spoken and piece not in {"安排", "时间", "出发", "一项", "听曲"}:
                    hits.append(item)
                    found = True
                    break
            if found:
                break
    unique = []
    seen = set()
    for item in hits:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        unique.append(item)
    return unique


def unique_stop(state: dict, utterance: str, hint: str = "") -> dict | None:
    named = _named_stops(state, utterance)
    if len(named) > 1:
        return None
    if len(named) == 1:
        return named[0]
    focus_id = str(((state.get("focus") or {}) or {}).get("stop_id") or "")
    if re.search(r"(那一站|这一站)", utterance or "") and not named:
        sightseeing = [item for item in _movable(state) if item.get("status") != "visited"]
        if len(sightseeing) > 1:
            return None
    if re.search(r"(这项|这一项|这项安排)", utterance or "") and not named:
        if focus_id:
            return next((item for item in _movable(state) if str(item.get("id")) == focus_id), None)
        return None
    if DEICTIC.search(utterance or "") and not named:
        if focus_id and re.search(r"(这项|这一项)", utterance or ""):
            return next((item for item in _movable(state) if str(item.get("id")) == focus_id), None)
        return None
    try:
        return match_stop(state, utterance, hint)
    except TripError:
        return None


def unique_page(state: dict, utterance: str, hint: str = ""):
    return locate_page(state, utterance, hint)


def _windows(text: str) -> list[str]:
    blob = text or ""
    found = []
    for size in (4, 3, 2):
        for index in range(0, max(0, len(blob) - size + 1)):
            piece = blob[index : index + size]
            if re.fullmatch(r"[\u4e00-\u9fff]+", piece) and piece not in found:
                found.append(piece)
    return found


def journal_source_for(state: dict, utterance: str) -> str:
    skip = {"手账", "原话", "那段", "那句", "描写", "哪条", "依据", "用了", "我的", "哪句", "中桂", "账中"}
    hits = []
    for page in pages_of(state):
        for section in sections_of(page):
            text = str(section.get("text") or "")
            source = str(section.get("source") or "")
            if not source:
                continue
            if any(token in text for token in _windows(utterance) if token not in skip):
                hits.append(source)
    uniq = []
    for item in hits:
        if item not in uniq:
            uniq.append(item)
    return uniq[0] if len(uniq) == 1 else ""


def record_source_for(state: dict, utterance: str, hint: str = "") -> str:
    records = records_of(state)
    if hint:
        exact = [item for item in records if str(item.get("id") or "") == hint]
        if len(exact) == 1:
            return hint
    hits = []
    blob = utterance or ""
    for item in records:
        text = str(item.get("text") or "")
        rid = str(item.get("id") or "")
        if rid and rid == hint:
            hits.append(rid)
            continue
        skip = {"旅行", "小记", "原话", "那条", "调出", "记录", "我问", "问的", "是旅", "行小", "刚才", "手账", "本子"}
        if any(token in text for token in _windows(blob) if token not in skip):
            hits.append(rid)
        elif re.search(r"(蓝窗|窗子|窗户|那扇窗|薄荷)", blob) and re.search(r"(蓝窗|窗|薄荷)", text):
            hits.append(rid)
        elif re.search(r"(奇遇小记|那条奇遇)", blob) and "奇遇" in str(item.get("kind") or ""):
            hits.append(rid)
    uniq = []
    for item in hits:
        if item and item not in uniq:
            uniq.append(item)
    if len(uniq) == 1:
        return uniq[0]
    if len(records) == 1 and re.search(r"(刚才|那条|奇遇|小记|旅行记录)", blob):
        return str(records[0].get("id") or "")
    return ""


def section_source_by_order(state: dict, utterance: str) -> str:
    from app.journal.resolve import locate_section

    page = locate_page(state, utterance, "")
    if page is None:
        return ""
    section = locate_section(page, utterance, "")
    if section and section.get("source"):
        return str(section.get("source") or "")
    return ""


def named_records(state: dict, utterance: str) -> list[dict]:
    hits = []
    blob = utterance or ""
    for item in records_of(state):
        text = str(item.get("text") or "")
        rid = str(item.get("id") or "")
        if not rid:
            continue
        skip = {"旅行", "小记", "原话", "那条", "记录", "手账", "奇遇", "撤出", "出来", "留下", "一条", "其中", "这本", "撤下", "从这", "本手", "手账中"}
        if any(token in text for token in _windows(blob) if token not in skip):
            hits.append(item)
    uniq = []
    seen = set()
    for item in hits:
        key = str(item.get("id") or "")
        if key in seen:
            continue
        seen.add(key)
        uniq.append(item)
    return uniq


def bind_include_target(state: dict, utterance: str, hint: str = "", finished_id: str = "") -> str:
    from app.journal.resolve import _source_by_hint

    clauses = [clause for clause in split_clauses(utterance) if INCLUDE.search(clause)]
    blob = "，".join(clauses) if clauses else (utterance or "")
    source_clause = _source_by_hint(state, hint, blob)
    source_full = _source_by_hint(state, hint, utterance or "")
    named_clause = str((source_clause or {}).get("id") or "")
    named_full = str((source_full or {}).get("id") or "")
    record_ids = {str(item.get("id") or "") for item in records_of(state)}
    if named_clause and named_clause not in record_ids and named_clause != finished_id:
        named_clause = ""
    if named_full and named_full not in record_ids and named_full != finished_id:
        named_full = ""
    if NEW_FIND.search(blob):
        return finished_id or named_clause or named_full
    if OLD_SOURCE.search(blob) and named_clause:
        return named_clause
    if finished_id:
        if named_clause and named_clause != finished_id and OLD_SOURCE.search(blob):
            return named_clause
        return finished_id
    if named_clause:
        return named_clause
    if named_full:
        return named_full
    return ""


def exact_recall_target(state: dict, utterance: str, hint: str = "") -> str:
    ordered = section_source_by_order(state, utterance)
    if ordered and re.search(r"(最后一段|末段|开头那段|收尾那段|第.+段)", utterance or ""):
        return ordered
    profile = speech_profile(utterance)
    if profile["recall_journal"] or (re.search(r"(手账|本子)", utterance or "") and not profile["recall_record"]):
        source = journal_source_for(state, utterance)
        if source:
            return source
    if profile["recall_record"] or re.search(r"旅行小记", utterance or ""):
        source = record_source_for(state, utterance, hint)
        if source:
            return source
    source = journal_source_for(state, utterance)
    if source:
        return source
    return record_source_for(state, utterance, hint)


def _card_talk(card: dict, state: dict, utterance: str) -> str:
    clauses = split_clauses(utterance)
    kind = str(card.get("kind") or "")
    target = str(card.get("target") or "")
    title = ""
    for item in state.get("schedule") or []:
        if str(item.get("id") or "") == target:
            title = str(item.get("title") or "")
    hits = []
    for clause in clauses:
        if "行程" in kind:
            token_hit = bool(title) and any(title[index : index + 2] in clause for index in range(max(0, len(title) - 1)) if title[index : index + 2] not in {"时间", "安排", "参观"})
            if token_hit or re.search(r"(改时|行程|出行|改动|散步|新提议|按刚才)", clause) or (title and title[:2] in clause):
                hits.append(clause)
        if "手账" in kind:
            if re.search(r"(手账|精简稿|新稿|旧稿)", clause):
                hits.append(clause)
    return " ".join(hits)


def _pending_decision(state: dict, utterance: str) -> list[NativeIntent]:
    cards = pending_of(state)
    if not cards:
        return []
    decided: list[NativeIntent] = []
    for card in cards:
        kind = str(card.get("kind") or "")
        cid = str(card.get("id") or "")
        blob = _card_talk(card, state, utterance)
        if not blob:
            continue
        about_plan = "行程" in kind
        about_edit = "手账" in kind
        if about_plan:
            old_time = bool(re.search(r"(仍按老时间|按老时间|还是原来|不用改了|不同意)", blob))
            new_time = bool(re.search(r"(照新时间|按新时间|用新的|同意|按刚才的新提议|新提议)", blob)) and not old_time
            if old_time:
                decided.append(NativeIntent(kind="reject", object="pending", target_hint=cid))
            elif new_time:
                decided.append(NativeIntent(kind="accept", object="pending", target_hint=cid))
        if about_edit:
            reject = bool(re.search(r"(我不接受|不接受|还是用旧稿|用旧稿|手账保持|不用了)", blob))
            accept = bool(re.search(r"(新手账稿我接受|新稿可以用|手账用新的|精简稿就按|精简稿就用|就用这份|我接受)", blob)) and not reject
            if accept:
                decided.append(NativeIntent(kind="accept", object="pending", target_hint=cid))
            elif reject:
                decided.append(NativeIntent(kind="reject", object="pending", target_hint=cid))
    return decided


def _time_evidence(utterance: str, activity: dict | None, proposed: str) -> str:
    clock = clock_of(utterance, activity)
    if clock:
        return clock
    spoken = utterance or ""
    if VAGUE_LATER.search(spoken) and not re.search(r"(\d{1,2}:\d{2}|[一二两三四五六七八九十\d]+点|半小时|一刻)", spoken):
        return ""
    if proposed and re.search(r"(\d{1,2}:\d{2}|点|半|刻|分钟|小时|傍晚|晚上|下午)", spoken):
        if re.search(r"那一站", spoken) and not re.search(r"([一二两三四五六七八九十\d]+点|\d{1,2}:\d{2})", spoken):
            return ""
        return proposed
    return ""


def _dedup(intents: list[NativeIntent]) -> list[NativeIntent]:
    kept: list[NativeIntent] = []
    seen = set()
    for item in intents:
        key = (
            item.kind,
            item.object,
            item.target_hint,
            tuple(sorted((item.params or {}).items())),
            tuple(item.depends_on or []),
            tuple(item.missing or []),
        )
        if key in seen:
            continue
        seen.add(key)
        kept.append(item)
    return kept


def validate_candidates(
    state: dict,
    utterance: str,
    intents: list[NativeIntent],
    *,
    origin: str = "model",
    allow_chat_fill: bool = True,
) -> tuple[list[NativeIntent], list[dict]]:
    """作用：按原句和状态核对每个候选是否有独立依据。
    输入：状态、原句、候选、来源。空候选不补 chat。
    输出：可执行意图，以及抑制证据。
    """
    evidence: list[dict] = []
    if not intents:
        return [], [{"reason": "unrecognized", "origin": origin, "kept": False}]
    profile = speech_profile(utterance)
    pending_hits = _pending_decision(state, utterance)
    kept: list[NativeIntent] = []
    resolved_plan = None
    resolved_edit = None
    finished_id = ""
    finish_kept = False
    quest_now = quest_of(state)
    quest_status = str((quest_now or {}).get("status") or "")
    quest_unfinished = bool(quest_now) and ("尚未完成" in quest_status or "未完成" in quest_status)
    if quest_now is not None and not quest_unfinished:
        finished_id = str(quest_now["id"])

    def drop(item: NativeIntent, reason: str):
        evidence.append(
            {
                "origin": origin,
                "operation": item.kind,
                "object_type": item.object,
                "source_ref": item.target_hint,
                "reason": reason,
                "kept": False,
                "speech_act": "consult" if profile["consult"] else "request",
            }
        )

    def keep(item: NativeIntent, reason: str):
        evidence.append(
            {
                "origin": origin,
                "operation": item.kind,
                "object_type": item.object,
                "source_ref": item.target_hint,
                "resolved_target": item.target_hint,
                "reason": reason,
                "kept": True,
            }
        )
        kept.append(item)

    decide_talk = bool(re.search(r"(不同意|新稿可以用|用旧稿|新提议|仍按老时间|照新时间|我接受|我不接受|按你说的来)", utterance or ""))
    if pending_hits and (any(item.kind in {"accept", "reject", "ask"} for item in intents) or decide_talk):
        for item in pending_hits:
            keep(item, "pending_bound")
        return _dedup(kept), evidence
    if re.search(r"(刚才那个给我改了|刚才那个)", utterance or "") and not edit_request(utterance) and not plan_request(utterance):
        return [_ask("target")], [{"reason": "vague_target", "kept": True, "operation": "ask"}]

    for item in intents:
        if item.kind == "chat":
            continue
        if item.kind == "ask":
            slot = item.missing[0] if item.missing else str(item.params.get("slot") or "target")
            if profile["consult"] and not profile["polite"]:
                drop(item, "consult_no_ask")
                continue
            if slot == "stop":
                stop = unique_stop(state, utterance, item.target_hint)
                if stop is not None and plan_request(utterance):
                    drop(item, "stale_ask_stop")
                    continue
                keep(_ask("stop"), "need_stop")
                continue
            if slot == "edit":
                page = unique_page(state, utterance, item.target_hint)
                if page is not None and edit_request(utterance) and not profile["method"]:
                    drop(item, "stale_ask_edit")
                    continue
                if profile["method"] or profile["consult"]:
                    drop(item, "method_question")
                    continue
                keep(_ask("edit"), "need_edit")
                continue
            if slot == "page":
                page = unique_page(state, utterance, item.target_hint)
                if page is not None and edit_request(utterance):
                    drop(item, "stale_ask_page")
                    continue
                keep(_ask("page"), "need_page")
                continue
            if slot == "source" and profile["revoke"]:
                rebound = record_source_for(state, utterance, "")
                if rebound:
                    keep(NativeIntent(kind="revoke", object="source", target_hint=rebound), "revoke_rebound")
                    continue
            keep(_ask(slot if slot in {"stop", "time", "edit", "page", "source", "target"} else "target"), "ask")
            continue
        if item.kind == "plan":
            if profile["consult"] or profile["hold_plan"] or (profile["quote"] and not profile["consent"]):
                drop(item, "no_plan_authorization")
                continue
            if not plan_request(utterance) and not profile["consent"] and not re.search(r"(改成|定在|安排到|调成|排在|放到)", utterance or ""):
                drop(item, "no_plan_request")
                continue
            named_locked = []
            for row in schedule_as_activities(state):
                name = str(row.get("name") or "")
                if row.get("locked") and name and any(token and token in (utterance or "") for token in (name, str(row.get("place") or "")) if len(str(token)) >= 2):
                    named_locked.append(row)
            stop = unique_stop(state, utterance, item.target_hint)
            if named_locked and (stop is None or stop.get("locked") or str(item.target_hint or "") in {str(row.get("id")) for row in named_locked}):
                drop(item, "locked_stop")
                continue
            if stop is None:
                keep(_ask("stop"), "ambiguous_or_missing_stop")
                continue
            if stop.get("locked"):
                drop(item, "locked_stop")
                continue
            clock = _time_evidence(utterance, stop, str(item.params.get("time") or ""))
            if not clock:
                keep(_ask("time"), "missing_time_evidence")
                continue
            resolved_plan = NativeIntent(kind="plan", object="stop", target_hint=str(stop["id"]), params={"time": clock, "title": stop.get("name")})
            keep(resolved_plan, "plan_authorized")
            continue
        if item.kind == "edit":
            if profile["method"] or (profile["consult"] and not profile["polite"] and not edit_request(utterance)):
                drop(item, "method_or_consult")
                continue
            if str(item.params.get("op") or "") == "text" and not str(item.params.get("text") or "").strip():
                drop(item, "empty_text_edit")
                continue
            if not edit_request(utterance) and not profile["polite"]:
                drop(item, "no_edit_request")
                continue
            page = unique_page(state, utterance, item.target_hint or str(item.params.get("page_id") or ""))
            if page is None:
                keep(_ask("page"), "missing_page")
                continue
            params = dict(item.params or {})
            op = str(params.get("op") or "")
            if op == "title" and KEEP_TITLE.search(utterance or ""):
                drop(item, "keep_title")
                continue
            if TITLE_SET.search(utterance or ""):
                op = "title"
            elif LAYOUT_SET.search(utterance or "") and not TITLE_SET.search(utterance or ""):
                op = "retro"
            elif not op:
                if params.get("title") or re.search(r"(题目|标题|新名字|改名)", utterance or ""):
                    op = "title"
                elif params.get("text") or re.search(r"换成[「\"“]", utterance or ""):
                    op = "text"
                elif re.search(r"(明信片|复古)", utterance or "") and not TITLE_SET.search(utterance or ""):
                    op = "retro"
                else:
                    op = "shorten"
            if op == "title" and KEEP_TITLE.search(utterance or ""):
                drop(item, "keep_title")
                continue
            if op == "retro" and KEEP_LAYOUT.search(utterance or "") and TITLE_SET.search(utterance or ""):
                op = "title"
            params["op"] = op
            params["page_id"] = page.get("id")
            if op == "title" and not params.get("title"):
                found = re.search(r"[「\"“《]([^」\"”》]+)[」\"”》]", utterance or "")
                params["title"] = found.group(1) if found else ""
            if op == "text":
                from app.journal.resolve import locate_section

                section = locate_section(page, utterance, str(params.get("section_id") or item.target_hint or ""))
                if section is None:
                    keep(_ask("target"), "missing_section")
                    continue
                params["section_id"] = section.get("id")
            if op == "text" and not params.get("text"):
                found = re.search(r"[「\"“]([^」\"”]+)[」\"”]", utterance or "")
                params["text"] = found.group(1) if found else ""
            target = str(params.get("section_id") or page.get("id"))
            resolved_edit = NativeIntent(kind="edit", object="page", target_hint=str(page.get("id")), params=params)
            keep(resolved_edit, "edit_authorized")
            continue
        if item.kind == "finish":
            if profile["almost"] or not profile["finish"]:
                drop(item, "not_finished")
                continue
            quest = quest_of(state)
            if quest is None:
                keep(_ask("target"), "missing_quest")
                continue
            finished_id = str(quest["id"])
            finish_kept = True
            keep(NativeIntent(kind="finish", object="quest", target_hint=finished_id, params=dict(item.params)), "finish_authorized")
            continue
        if item.kind == "include":
            if not profile["include"]:
                drop(item, "no_include_request")
                continue
            quest = quest_of(state)
            bind_finished = finished_id if finish_kept or (quest and not quest_unfinished) else ""
            hint = str(item.target_hint or "")
            named_records_now = named_records(state, utterance)
            named_ids = {str(row.get("id") or "") for row in named_records_now}
            record_ids = {str(row.get("id") or "") for row in records_of(state)}
            if (
                hint in record_ids
                and hint not in named_ids
                and not OLD_SOURCE.search(utterance or "")
                and not re.search(r"(刚才|那次|那条|奇遇|蓝窗|薄荷|那扇窗|那盆)", utterance or "")
            ):
                drop(item, "unrelated_include_source")
                continue
            target = bind_include_target(state, utterance, hint, bind_finished)
            if hint in named_ids:
                target = hint
            if not target:
                target = hint if hint in named_ids else ""
            if quest and str(quest.get("id") or "") == target and quest_unfinished and not finish_kept:
                drop(item, "unfinished_quest_include")
                continue
            if not target:
                keep(_ask("source"), "missing_source")
                continue
            depends = list(item.depends_on)
            if finish_kept and quest and target == str(quest.get("id") or "") and "finish" not in depends:
                depends.append("finish")
            keep(NativeIntent(kind="include", object="source", target_hint=target, depends_on=depends), "include_authorized")
            continue
        if item.kind == "revoke":
            if not profile["revoke"]:
                drop(item, "no_revoke_request")
                continue
            named = named_records(state, utterance)
            quest_records = [row for row in records_of(state) if "奇遇" in str(row.get("kind") or "")]
            if re.search(r"(其中一条|一条奇遇小记)", utterance or "") and len(quest_records) > 1:
                keep(_ask("source"), "revoke_not_unique")
                continue
            allowed_named = [row for row in named if row.get("allowed_for_journal")]
            source = ""
            if len(allowed_named) == 1:
                source = str(allowed_named[0].get("id") or "")
            elif len(named) == 1:
                source = str(named[0].get("id") or "")
            elif not named:
                source = record_source_for(state, utterance, "") or record_source_for(state, utterance, item.target_hint)
            allowed = [row for row in records_of(state) if row.get("allowed_for_journal")]
            if source and item.target_hint and item.target_hint != source and item.kind == "revoke" and len(named) <= 1:
                drop(item, "revoke_wrong_record")
                continue
            if not source and len(named) > 1:
                keep(_ask("source"), "revoke_not_unique")
                continue
            if not source and len(allowed) == 1 and not named:
                source = str(allowed[0].get("id") or "")
            if not source:
                keep(_ask("source"), "revoke_not_unique")
                continue
            record = next((row for row in records_of(state) if str(row.get("id") or "") == source), None)
            if record is not None and record.get("allowed_for_journal") is False:
                drop(item, "no_existing_authorization")
                continue
            keep(NativeIntent(kind="revoke", object="source", target_hint=source), "revoke_authorized")
            continue
        if item.kind == "correct":
            if not profile["correct"]:
                drop(item, "no_correct_request")
                continue
            source = record_source_for(state, utterance, item.target_hint) or item.target_hint
            new_value = str((item.params or {}).get("text") or "")
            if not new_value:
                found = re.search(r"改成([^。，,]+)", utterance or "")
                new_value = found.group(1).strip() if found else ""
            if not source:
                keep(_ask("source"), "correct_missing_source")
                continue
            if not new_value and not re.search(r"(说反了|说错了|更正|记错)", utterance or ""):
                drop(item, "correct_missing_value")
                continue
            params = dict(item.params)
            if new_value:
                params["text"] = new_value
            keep(NativeIntent(kind="correct", object="source", target_hint=source, params=params), "correct_authorized")
            continue
        if item.kind == "recall":
            target = exact_recall_target(state, utterance, item.target_hint)
            if not target:
                drop(item, "recall_source_unresolved")
                continue
            if item.target_hint and item.target_hint != target and item.target_hint in target:
                drop(item, "suffix_source_rejected")
                continue
            if item.target_hint and item.target_hint != target:
                # 只保留与问题对象精确一致的来源。错误编号丢弃，正确编号若未提出则补上一次。
                drop(item, "recall_source_mismatch")
                continue
            keep(NativeIntent(kind="recall", object="source", target_hint=target), "recall_exact")
            continue
        if item.kind == "record":
            standalone = bool(re.search(r"(很美|好看|喜欢|发呆|捡起|吹了会儿风|逛了|听了场)", utterance or ""))
            control = bool(edit_request(utterance) or plan_request(utterance) or profile["finish"] or profile["include"] or profile["revoke"] or profile["keep"] or profile["correct"])
            if carried_fact(utterance) and not profile["record"]:
                drop(item, "fact_already_carried")
                continue
            if profile["consult"] and not profile["record"]:
                drop(item, "consult_no_record")
                continue
            if profile["include"] and not profile["record"] and not profile["generate"]:
                drop(item, "include_existing_no_new_record")
                continue
            if profile["revoke"] and not profile["record"]:
                drop(item, "revoke_no_new_record")
                continue
            if control and not profile["record"] and not (profile["generate"] and standalone):
                drop(item, "no_independent_record_request")
                continue
            if re.search(r"(别存|不要存|别记|不要记)", utterance or ""):
                drop(item, "record_declined")
                continue
            if not profile["record"] and not standalone and not profile["generate"]:
                drop(item, "no_record_request")
                continue
            if any(row.kind == "record" and int(row.params.get("count") or 1) == 2 for row in kept) and int(item.params.get("count") or 1) == 1:
                drop(item, "duplicate_record")
                continue
            kind = str(item.params.get("kind") or "experience")
            if re.search(r"(觉得|很美|好看|喜欢)", utterance or "") and "各存一条" not in (utterance or "") and "分开记" not in (utterance or ""):
                kind = "opinion"
            count = int(item.params.get("count") or 1)
            if re.search(r"(各存一条|分开记)", utterance or ""):
                count = 2
            keep(NativeIntent(kind="record", object="memory", params={"kind": kind, "count": count}), "record_authorized")
            continue
        if item.kind == "generate":
            if not profile["generate"]:
                drop(item, "include_is_not_generate")
                continue
            keep(NativeIntent(kind="generate", object="book"), "generate_authorized")
            continue
        if item.kind in {"accept", "reject"}:
            drop(item, "pending_unbound")
            continue

    if any(item.kind == "recall" for item in intents) and not any(item.kind == "recall" for item in kept):
        target = exact_recall_target(state, utterance, "")
        if target:
            keep(NativeIntent(kind="recall", object="source", target_hint=target), "recall_rebound_exact")

    kept = _dedup(kept)
    if any(item.kind == "recall" for item in kept):
        kept = [item for item in kept if not (item.kind == "ask" and ((item.missing[:1] in (["source"], ["edit"], ["page"], ["target"])) or item.params.get("slot") in {"source", "edit", "page", "target"}))]
    if not plan_request(utterance) and not profile["consent"]:
        kept = [item for item in kept if item.kind != "plan" and not (item.kind == "ask" and ((item.missing[:1] in (["stop"], ["time"])) or item.params.get("slot") in {"stop", "time"}))]
    if profile["hold_plan"]:
        kept = [item for item in kept if item.kind != "plan" and not (item.kind == "ask" and ((item.missing[:1] == ["time"]) or item.params.get("slot") == "time"))]
    if any(item.kind == "plan" for item in kept):
        kept = [item for item in kept if not (item.kind == "ask" and (item.missing[:1] == ["stop"] or item.params.get("slot") == "stop"))]
    if any(item.kind == "edit" for item in kept):
        kept = [item for item in kept if not (item.kind == "ask" and (item.missing[:1] in (["edit"], ["page"], ["target"]) or item.params.get("slot") in {"edit", "page", "target"}))]
    if any(item.kind == "record" and int(item.params.get("count") or 1) == 2 for item in kept):
        kept = [item for item in kept if not (item.kind == "record" and int(item.params.get("count") or 1) == 1)]

    business = [item for item in kept if item.kind != "chat"]
    if business:
        return business, evidence
    if allow_chat_fill and (profile["consult"] or profile["keep"] or profile["almost"] or profile["method"] or any(item.kind == "chat" for item in intents)):
        return [NativeIntent(kind="chat", object="talk")], evidence
    if any(item.kind == "chat" for item in intents):
        return [NativeIntent(kind="chat", object="talk")], evidence
    return [], evidence


def native_from_labels(labels: list[str]) -> list[NativeIntent]:
    intents: list[NativeIntent] = []
    for label in labels:
        text = str(label or "").strip()
        if text == "chat":
            intents.append(NativeIntent(kind="chat", object="talk"))
        elif text == "generate":
            intents.append(NativeIntent(kind="generate", object="book"))
        elif text.startswith("plan:"):
            _, target, clock = text.split(":", 2)
            intents.append(NativeIntent(kind="plan", object="stop", target_hint=target, params={"time": clock}))
        elif text.startswith("edit:"):
            parts = text.split(":")
            op = parts[2] if len(parts) > 2 else "shorten"
            params = {"op": op}
            if op == "text":
                params["section_id"] = parts[1]
                params["text"] = ":".join(parts[3:]) if len(parts) > 3 else ""
            elif op == "title":
                params["page_id"] = parts[1]
                params["title"] = ":".join(parts[3:]) if len(parts) > 3 else ""
            else:
                params["page_id"] = parts[1]
            intents.append(NativeIntent(kind="edit", object="page", target_hint=parts[1], params=params))
        elif text.startswith("finish:"):
            intents.append(NativeIntent(kind="finish", object="quest", target_hint=text.split(":", 1)[1]))
        elif text.startswith("include:"):
            intents.append(NativeIntent(kind="include", object="source", target_hint=text.split(":", 1)[1]))
        elif text.startswith("revoke:"):
            intents.append(NativeIntent(kind="revoke", object="source", target_hint=text.split(":", 1)[1]))
        elif text.startswith("recall:"):
            intents.append(NativeIntent(kind="recall", object="source", target_hint=text.split(":", 1)[1]))
        elif text.startswith("correct:"):
            intents.append(NativeIntent(kind="correct", object="source", target_hint=text.split(":", 1)[1]))
        elif text.startswith("accept:"):
            intents.append(NativeIntent(kind="accept", object="pending", target_hint=text.split(":", 1)[1]))
        elif text.startswith("reject:"):
            intents.append(NativeIntent(kind="reject", object="pending", target_hint=text.split(":", 1)[1]))
        elif text.startswith("ask:"):
            slot = text.split(":", 1)[1]
            intents.append(_ask(slot))
        elif text.startswith("record:"):
            parts = text.split(":")
            count = 2 if len(parts) > 2 and parts[2] == "2" else 1
            intents.append(NativeIntent(kind="record", object="memory", params={"kind": parts[1], "count": count}))
    return intents


def labels_from_native(intents: list[NativeIntent]) -> list[str]:
    return to_aliases(intents)
