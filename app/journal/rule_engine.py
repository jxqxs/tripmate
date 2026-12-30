"""规则识别：先走旧 N48 解析，再补一般言语行为。不按题号分支。"""
from __future__ import annotations

import re

from app.journal.intent import parse_intent
from app.journal.intent_native import NativeIntent
from app.journal.resolve import pages_of, pending_of, quest_of, records_of, sections_of


HOLD_EDIT = re.compile(r"(不用改了|先不改|不同意|先不要改|(?<!要)不要改)")
ACCEPT_PENDING = re.compile(r"(按你说的来|可以用|用新的|同意|就按|按刚才的新提议)")
REJECT_PENDING = re.compile(r"(不用改了|不同意|先不改|先不要|(?<!要)不要改|还是用旧稿|用旧稿)")
CHAT_ACT = re.compile(
    r"(我就问问|只是问问|先不用你动手|暂时不要操作|还没答应|先按原计划|"
    r"差一点就|如何把|怎么结束|怎么完成|维持现在这样|没有要移走|"
    r"保持原安排|先不用动手|不要操作|要点哪里|自己试|我打算自己|"
    r"照原样放着|还得再找|只转给你)"
)
FINISH_ACT = re.compile(
    r"(做完了|做完啦|算我完成|算完成|标成已完成|标一下完成|确认完成|挑战结束|挑战达成|"
    r"任务做完|任务可以结了|已经收工|打个勾|打勾|打卡成功|过关|这一项我做完|这项算做完)"
)
ALMOST = re.compile(r"(差一点|差点就|还没做完|没有做完|未完成)")
INCLUDE_ACT = re.compile(r"(写进手账|加入手账|放进手账|收进手账|加进手账|编进|编到|加到我的旅行本|补到这趟手账|写到手账|一起收进)")
REVOKE_ACT = re.compile(r"(别再引用|撤下来|撤出来|撤出|取消.{0,12}权限|从这本手账中撤|从整本手账里撤|从手账里撤|撤回|移走|不许用)")
GENERATE_ACT = re.compile(r"(做成一本手账|编成一本手账|做一册旅行手账|做一册手账|重新编成一本|生成手账|做本手账|做成手账|重新生成整本|重新生成)")
RECORD_ACT = re.compile(r"(记好|各存一条|帮我记下|先记下来|分开记|存下来|写进旅行记录|替我存)")
RECALL_ACT = re.compile(r"(哪条原话|给我看原话|依据的是|最初是我怎么说|当时的原话|找出当时的原话|写的是谁说的)")
CORRECT_ACT = re.compile(r"(更正一下|说错了|说反了|改原记录|颜色我记错|把原记录改成)")
PLAN_ACT = re.compile(
    r"(定在|安排到|调整到|改到|改成|换到|提前|顺延|晚[一二两三四五六七八九十\d]+分钟|"
    r"往前挪|往后|往后顺|改个时间|比原来晚|比现在排的晚|比表上晚|比表上早|晚一刻|早一刻|"
    r"调成|排在|放到|跟着改|调好|挪晚)"
)
EDIT_ACT = re.compile(
    r"(精简|压短|省几行|删繁就简|简练|写短|起个新名字|题目换成|换成「|换成“|"
    r"末段换成|旧式明信片|复古明信片|这页|末页|最后一页|尾页|首页|开头那页|"
    r"改名|改名为|名字定成|排版)"
)
HOLD_PLAN_ACT = re.compile(r"(时间别碰|别碰|不要动计划|先不改了|别改时间|先别重排)")
HOLD_JOURNAL_ACT = re.compile(r"(只改手账|文字不要改|手账先)")
OPINION = re.compile(r"(觉得|感受|好闻|很美|好看|喜欢)")


def _pending_rule(state: dict, utterance: str) -> list[NativeIntent]:
    cards = pending_of(state)
    if not cards:
        return []
    intents: list[NativeIntent] = []
    parsed = parse_intent(utterance)
    decide_talk = bool(
        parsed.decide
        or HOLD_EDIT.search(utterance)
        or ACCEPT_PENDING.search(utterance)
        or REJECT_PENDING.search(utterance)
        or "新提议" in utterance
        or "旧稿" in utterance
    )
    if not decide_talk:
        return []
    for card in cards:
        kind = str(card.get("kind") or "")
        if "行程" in kind:
            title = ""
            target = str(card.get("target") or "")
            for item in state.get("schedule") or []:
                if str(item.get("id") or "") == target:
                    title = str(item.get("title") or "")
            related = utterance
            if title and title[:2] in utterance:
                related = utterance
            reject_plan = bool(re.search(r"(不同意|仍按老时间|按老时间|不用改了)", related))
            accept_plan = bool(re.search(r"(我同意|照新时间|按新时间|新提议|按刚才)", related)) and not reject_plan
            if parsed.reject_plan or reject_plan or (
                REJECT_PENDING.search(utterance)
                and "旧稿" not in utterance
                and ("行程" in utterance or "出行" in utterance or "散步" in utterance or "改动" in utterance or "不用改了" in utterance or "改时" in utterance)
            ):
                intents.append(NativeIntent(kind="reject", object="pending", target_hint=str(card.get("id"))))
            elif parsed.accept_plan or accept_plan or "新提议" in utterance or "按刚才" in utterance:
                intents.append(NativeIntent(kind="accept", object="pending", target_hint=str(card.get("id"))))
        if "手账" in kind:
            reject_edit = bool(re.search(r"(不用了|不接受|旧稿|还是用旧)", utterance))
            accept_edit = bool(re.search(r"(就用这份|我接受|新稿可以用|手账用新的|精简稿就按)", utterance)) and not reject_edit
            if parsed.accept_edit or accept_edit or (ACCEPT_PENDING.search(utterance) and ("手账" in utterance or "精简" in utterance or "新稿" in utterance) and "旧稿" not in utterance and not reject_edit):
                intents.append(NativeIntent(kind="accept", object="pending", target_hint=str(card.get("id"))))
            elif parsed.hold_edit or reject_edit or "旧稿" in utterance or "还是用旧" in utterance:
                intents.append(NativeIntent(kind="reject", object="pending", target_hint=str(card.get("id"))))
    return intents


def _speech_chat(text: str) -> bool:
    if ALMOST.search(text):
        return True
    if CHAT_ACT.search(text) and not FINISH_ACT.search(text):
        return True
    if re.search(r"(朋友说|要是把).{0,24}(还没答应|我就问问|保持原安排)", text):
        return True
    return False


def _general(state: dict, text: str) -> list[NativeIntent]:
    intents: list[NativeIntent] = []
    if RECALL_ACT.search(text) or re.search(r"(最后一段|最后一页).{0,12}(原话|谁说的)", text):
        intents.append(NativeIntent(kind="recall", object="source", target_hint=text))
    if CORRECT_ACT.search(text):
        intents.append(NativeIntent(kind="correct", object="source", target_hint=text, params={"text": text}))
    finish = bool(FINISH_ACT.search(text)) and not ALMOST.search(text)
    include = bool(INCLUDE_ACT.search(text)) and "别往手账" not in text and "不入手账" not in text and "留在旅行记录" not in text
    if finish:
        quest = quest_of(state)
        intents.append(NativeIntent(kind="finish", object="quest", target_hint=str((quest or {}).get("id") or "")))
    if include:
        intents.append(NativeIntent(kind="include", object="source", target_hint=text, depends_on=[0] if finish else []))
    if REVOKE_ACT.search(text) and "没有要移走" not in text and "维持现在" not in text:
        intents.append(NativeIntent(kind="revoke", object="source", target_hint=text))
    if RECORD_ACT.search(text) or (GENERATE_ACT.search(text) and OPINION.search(text)):
        count = 2 if "各存一条" in text or "分开记" in text else 1
        kind = "opinion" if OPINION.search(text) and "各存一条" not in text else "experience"
        intents.append(NativeIntent(kind="record", object="memory", params={"kind": kind, "count": count}))
    if GENERATE_ACT.search(text):
        intents.append(NativeIntent(kind="generate", object="book"))
    plan = bool(PLAN_ACT.search(text)) and not HOLD_PLAN_ACT.search(text)
    if re.search(r"(原记录|小记|说反了)", text) and not re.search(r"(日程|行程|开场)", text):
        plan = False
    if plan:
        missing = ["time"] if (re.search(r"(改个时间|挪晚些|再晚些)", text) and not re.search(r"(\d|点|半|刻|分钟|小时)", text)) else []
        intents.append(NativeIntent(kind="plan", object="stop", missing=missing, params={"time": ""}))
    if EDIT_ACT.search(text) and not HOLD_JOURNAL_ACT.search(text) or (
        EDIT_ACT.search(text) and ("只改手账" in text or "文字不要改" in text or "简练" in text or "精简" in text)
    ):
        params: dict = {}
        if re.search(r"(旧式明信片|复古明信片|明信片的样子)", text):
            params["op"] = "retro"
        elif re.search(r"(题目换成|起个新名字|新名字|改名为|名字定成)", text):
            params["op"] = "title"
            found = re.search(r"[「\"“]([^」\"”]+)[」\"”]", text)
            params["title"] = found.group(1) if found else ""
        elif re.search(r"(压紧凑|紧凑些|少写几行)", text):
            params["op"] = "shorten"
        elif re.search(r"(末段换成|换成[「\"“])", text):
            params["op"] = "text"
            found = re.search(r"[「\"“]([^」\"”]+)[」\"”]", text)
            params["text"] = found.group(1) if found else ""
        elif re.search(r"(精简|压短|省几行|删繁就简|简练|写短)", text):
            params["op"] = "shorten"
        intents.append(NativeIntent(kind="edit", object="page", target_hint=text, params=params, missing=["edit"] if not params.get("op") else []))
    if re.search(r"(改改手账|把手账改一下)", text) and not EDIT_ACT.search(text):
        intents.append(NativeIntent(kind="ask", object="clarify", missing=["edit"], params={"slot": "edit"}))
    return intents


def recognize_rule(state: dict, utterance: str) -> list[NativeIntent]:
    """作用：用现有规则路由理解本轮原句，并补上状态里的对象线索。
    输入：最小业务状态、用户原句。不得传入题号。
    输出：原生意图列表。
    """
    text = utterance or ""
    if _speech_chat(text):
        return [NativeIntent(kind="chat", object="talk")]
    pending_hits = _pending_rule(state, text)
    if pending_hits:
        return pending_hits
    parsed = parse_intent(text)
    if "还没决定" in text or parsed.route == "chat" or (parsed.chat and parsed.route in {"chat", "none"} and not parsed.plan and not parsed.edit):
        if parsed.route == "chat" or parsed.hold_plan or parsed.chat:
            return [NativeIntent(kind="chat", object="talk")]
    if parsed.route == "ask":
        return [NativeIntent(kind="ask", object="clarify", missing=[parsed.ask or "target"], params={"slot": parsed.ask or "target"})]
    intents: list[NativeIntent] = []
    if (parsed.route in {"plan", "mixed"} or parsed.plan) and not re.search(r"取消.{0,16}权限", text):
        missing = ["time"] if parsed.missing_time else []
        intents.append(NativeIntent(kind="plan", object="stop", missing=missing, params={"time": ""}))
    if (parsed.route in {"patch", "mixed"} or parsed.edit) and not RECALL_ACT.search(text) and not re.search(r"(最后一段|最后一页).{0,12}(原话|谁说的)", text):
        pages = pages_of(state)
        page_no = parsed.page
        if page_no and pages and page_no > len(pages):
            intents.append(NativeIntent(kind="ask", object="clarify", missing=["page"], params={"slot": "page", "page": page_no}))
        else:
            params: dict = {"page": page_no}
            if parsed.title:
                params["op"] = "title"
                params["title"] = parsed.title
            elif parsed.replacement:
                params["op"] = "text"
                params["text"] = parsed.replacement
                params["section"] = parsed.section
            elif parsed.retro:
                params["op"] = "retro"
            elif parsed.shorten or parsed.half:
                params["op"] = "shorten"
            elif re.search(r"(题目换成|起个新名字|改名为|名字定成)", text):
                params["op"] = "title"
                found = re.search(r"[「\"“]([^」\"”]+)[」\"”]", text)
                params["title"] = found.group(1) if found else ""
            elif re.search(r"(压紧凑|紧凑些|少写几行)", text):
                params["op"] = "shorten"
            else:
                params["op"] = ""
            hint = ""
            if page_no and pages and 1 <= page_no <= len(pages):
                hint = str(pages[page_no - 1].get("id") or "")
            intents.append(NativeIntent(kind="edit", object="page", target_hint=hint or text, params=params, missing=["edit"] if not params.get("op") else []))
    if parsed.finish and not ALMOST.search(text):
        quest = quest_of(state)
        intents.append(NativeIntent(kind="finish", object="quest", target_hint=str((quest or {}).get("id") or ""), params={"note": parsed.observation}))
    if parsed.include:
        hint = ""
        records = records_of(state)
        if parsed.finish and quest_of(state):
            hint = str(quest_of(state).get("id") or "")
        elif len(records) == 1:
            hint = str(records[0].get("id") or "")
        intents.append(NativeIntent(kind="include", object="source", target_hint=hint, depends_on=[0] if parsed.finish else []))
    if parsed.revoke:
        intents.append(NativeIntent(kind="revoke", object="source", target_hint=""))
    if parsed.correct:
        intents.append(NativeIntent(kind="correct", object="source", target_hint="", params={"text": text}))
    if parsed.recall or RECALL_ACT.search(text) or re.search(r"(最后一段|最后一页).{0,12}(原话|谁说的)", text):
        hint = ""
        for page in pages_of(state):
            for section in sections_of(page):
                blob = str(section.get("text") or "")
                if "车票" in text and "车票" in blob:
                    hint = str(section.get("source") or section.get("id") or "")
        intents.append(NativeIntent(kind="recall", object="source", target_hint=hint))
    if parsed.route == "record" or re.search(r"(记下这句|帮我记下|分开记|先记下来)", text) or (
        parsed.generate and re.search(r"(很美|好看|喜欢|先记|记下|坐了一会儿)", text)
    ):
        count = 2 if "分开记" in text else 1
        kind = "opinion" if re.search(r"(很美|好看|喜欢)", text) and "先记" not in text else "experience"
        if "很美" in text and "做本手账" in text:
            kind = "opinion"
        intents.append(NativeIntent(kind="record", object="memory", params={"kind": kind, "count": count}))
    if parsed.generate:
        intents.append(NativeIntent(kind="generate", object="book"))
    if parsed.hold_journal and parsed.plan:
        intents = [item for item in intents if item.kind == "plan"]
    if parsed.hold_plan and parsed.edit:
        intents = [item for item in intents if item.kind == "edit"]
    extra = _general(state, text)
    if not intents:
        intents = extra
    else:
        have = {item.kind for item in intents}
        for item in extra:
            if item.kind not in have:
                intents.append(item)
                have.add(item.kind)
            elif item.kind == "edit":
                current = next(row for row in intents if row.kind == "edit")
                if not current.params.get("op") and item.params.get("op"):
                    current.params.update(item.params)
                    current.missing = []
                    current.target_hint = current.target_hint or item.target_hint
    if HOLD_PLAN_ACT.search(text):
        intents = [item for item in intents if item.kind != "plan"]
    if "文字不要改" in text:
        intents = [item for item in intents if not (item.kind == "edit" and item.params.get("op") == "text")]
    return intents
