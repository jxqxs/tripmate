"""把一轮用户话收成结构化意图。路由和执行共用这一份结果，不按题号分支。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


PLAN_MARK = re.compile(
    r"(别去|取消|改到|改成|挪到|推到|往后挪|往后挪挪|往后推|推迟|延后|晚半小时|晚一点|晚半个小时|"
    r"顺一个钟头|顺一个小时|顺一个半小时|推迟半小时|改晚一点|往后顺|七点一刻|晚上七点|"
    r"放晚|再晚些|再晚一点|推半小时|晚上七点一刻)"
)
EDIT_MARK = re.compile(
    r"(第[一二三四五六七八九十\d]+页|第[一二三四五六七八九十\d]+张|第二张手账|写短|收短|压短|压到|精简|收一收|"
    r"标题|换成|轻快|啰嗦|太密|老明信片|复古|名字定成|版式)"
)
FINISH_MARK = re.compile(r"(做完了|算我完成|标一下完成|确认完成|挑战结束|挑战完成|任务做完|任务完成了|奇遇完成|完成了这次奇遇|这次奇遇完成|这一项我做完|这一项找到了)")
INCLUDE_MARK = re.compile(r"(写进手账|加入手账|放进手账|放进这本手账|收进手账|收进去|留点位置|写进去|放在今天的手账|一起收进|放进去|重新放进)")
REVOKE_MARK = re.compile(r"(从手账.{0,8}(移出|拿掉|去掉|撤出)|手账中都去掉|别再把.{0,12}用进|别写这段|不要写|这段别放|撤回|撤出来|退出手账|只撤)")
DECIDE_REJECT_PLAN = re.compile(r"(出行改动我不同意|行程先不改|行程不同意|不同意.{0,6}行程|行程.{0,6}不同意|不调整了|先作废|原来的时间挺好)")
DECIDE_ACCEPT_EDIT = re.compile(r"(第二页那个新稿可以用|手账用新的|新稿可以用|手账新稿|精简的版本我采纳|版本我采纳)")
DECIDE_ACCEPT_PLAN = re.compile(r"(行程用新的)")
DECIDE_HOLD_EDIT = re.compile(r"(手账先不改)")
HOLD_JOURNAL = re.compile(
    r"((手账|第[一二三四五六七八九十\d]+页|这段).{0,10}(先别动|先不要动|不要动|先别改|不要改|先不要改|先不要动))"
    r"|((先别动|先不要动|不要动|先别改|先不要改).{0,8}(手账|页|段))"
    r"|手账先不要动"
)
HOLD_PLAN = re.compile(r"(不要动计划|先不改了|几点去先不改)")
ASK_HELP = re.compile(r"(只是问问|怎么改|先别改|先讲一下|从哪里点|我自己从哪里)")
NEGATE_FINISH = re.compile(r"(还没做完|没有做完|未完成|先别算完成|还没看清)")
CHAT_MARK = re.compile(r"(不要记录|不用替我记录|随口一说|随口说的|还没决定|会不会晚|别存|先别存|随便感慨|也别帮我记|先别算完成)")
GENERATE_MARK = re.compile(
    r"(给这趟旅行做本手账|做本手账|做一本手账|生成手账|把这趟做成手账|做成手账|做成一本手账|做成整本手账|生成这次旅行的手账|用它做一本手账|做成整本|做一册|重新生成整本|重新生成|重新做一本|再重新做整本|每天一页|重新排一下|再排一本)"
)
RECALL_MARK = re.compile(r"(为什么写到|给我看原话|为何这么写|为什么这么写|最初是我怎么说|当时的原话|找出当时的原话|写的是谁说的|原话怎么说|当时我说的原话|原话是什么)")
CORRECT_MARK = re.compile(r"(我说错了|说错了|写错了|说反了|更正一下|改原记录|把原记录改成|帮我把旅行记录里的.{0,12}改掉)")
VAGUE_EDIT = re.compile(r"(把手账改一下|手账改一下)")
VAGUE_TARGET = re.compile(r"(刚才那个给我改了|刚才那个)")
DEICTIC_STOP = re.compile(r"(那一站|这一站)")
LAST_SIGHT = re.compile(r"(最后一个游览|最后一项)")
PAGE_ORD = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
SHORTEN = re.compile(r"(写短|收短|压短|压到|精简|收一收|轻快|啰嗦)")


@dataclass
class TurnIntent:
    route: str = "none"
    plan: bool = False
    edit: bool = False
    finish: bool = False
    include: bool = False
    revoke: bool = False
    decide: bool = False
    reject_plan: bool = False
    accept_edit: bool = False
    accept_plan: bool = False
    hold_edit: bool = False
    hold_journal: bool = False
    hold_plan: bool = False
    chat: bool = False
    generate: bool = False
    recall: bool = False
    correct: bool = False
    ask: str = ""
    page: int | None = None
    section: int | None = None
    shorten: bool = False
    half: bool = False
    title: str = ""
    replacement: str = ""
    retro: bool = False
    last_sight: bool = False
    deictic_stop: bool = False
    observation: str = ""
    keep_note_only: bool = False
    missing_time: bool = False
    tokens: list[str] = field(default_factory=list)


def _page_of(text: str) -> int | None:
    found = re.search(r"第([一二三四五六七八九十\d]+)页", text)
    if found:
        token = found.group(1)
        return PAGE_ORD.get(token) or (int(token) if token.isdigit() else None)
    found = re.search(r"第([一二三四五六七八九十\d]+)张", text)
    if found and "照片" not in text:
        token = found.group(1)
        return PAGE_ORD.get(token) or (int(token) if token.isdigit() else None)
    if "第二张手账" in text or "第二页" in text:
        return 2
    if "第一页" in text or "第一张手账" in text:
        return 1
    return None


def _section_of(text: str) -> int | None:
    found = re.search(r"第([一二三四五六1-6])段", text)
    if not found:
        return None
    token = found.group(1)
    return PAGE_ORD.get(token) or (int(token) if token.isdigit() else None)


def _title_of(text: str) -> str:
    found = re.search(r"[《「\"]([^》」\"]+)[》」\"]", text)
    if found and ("标题" in text or "就用" in text or "名字定成" in text or "定成" in text):
        return found.group(1).strip()
    found = re.search(r"标题改成[「\"《]([^」\"》]+)[」\"》]", text)
    return found.group(1).strip() if found else ""


def _replacement_of(text: str) -> str:
    found = re.search(r"换成[「\"“]([^」\"”]+)[」\"”]", text)
    return found.group(1).strip() if found else ""


OBS_CUE = re.compile(r"(看到|看见|蓝窗|窗子|薄荷|窗台|罗勒|黄伞)")
CONTROL_CLAUSE = re.compile(r"(重新试一次|再重新做|重新做整本|重新生成|再排一本|挑战完成)")


def _observation_of(text: str) -> str:
    quoted = re.search(r"[“\"]([^”\"]+)[”\"]", text)
    if quoted:
        return quoted.group(1).strip()
    for piece in re.split(r"(?<=[。！？])", text):
        bit = piece.strip()
        if not OBS_CUE.search(bit):
            continue
        kept = []
        for clause in re.split(r"[，,]", bit):
            item = clause.strip(" 。")
            if not item or FINISH_MARK.search(item) or INCLUDE_MARK.search(item) or GENERATE_MARK.search(item) or CONTROL_CLAUSE.search(item):
                continue
            kept.append(item)
        if kept and any(OBS_CUE.search(item) for item in kept):
            note = "，".join(kept)
            return note if note.endswith("。") else note + "。"
    found = re.search(r"(我看到[^，。]+)", text)
    return found.group(1).strip() if found else ""


def _tokens_of(text: str) -> list[str]:
    tokens = []
    for piece in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        if piece not in {"刚才", "那条", "奇遇", "手账", "旅行", "记录", "这本", "今天", "一条", "那次", "旅行记录"}:
            tokens.append(piece)
    return tokens


def parse_intent(spoken: str) -> TurnIntent:
    text = spoken or ""
    intent = TurnIntent()
    intent.hold_journal = bool(HOLD_JOURNAL.search(text))
    intent.hold_plan = bool(HOLD_PLAN.search(text))
    intent.generate = bool(GENERATE_MARK.search(text))
    intent.recall = bool(RECALL_MARK.search(text))
    intent.correct = bool(CORRECT_MARK.search(text))
    intent.finish = bool(FINISH_MARK.search(text)) and not NEGATE_FINISH.search(text)
    intent.include = bool(INCLUDE_MARK.search(text)) and "先别放" not in text and "先别写" not in text
    if intent.include and not intent.finish and not re.search(r"(奇遇|窗子|窗户|蓝窗|薄荷|刚才那|旅行记录|那条|那扇窗)", text):
        intent.include = False
    intent.revoke = bool(REVOKE_MARK.search(text))
    intent.reject_plan = bool(DECIDE_REJECT_PLAN.search(text))
    intent.accept_edit = bool(DECIDE_ACCEPT_EDIT.search(text))
    intent.accept_plan = bool(DECIDE_ACCEPT_PLAN.search(text))
    intent.hold_edit = bool(DECIDE_HOLD_EDIT.search(text))
    intent.decide = intent.reject_plan or intent.accept_edit or intent.accept_plan or intent.hold_edit
    intent.plan = bool(PLAN_MARK.search(text)) and not intent.hold_plan and not intent.reject_plan
    intent.page = _page_of(text)
    intent.section = _section_of(text)
    intent.shorten = bool(SHORTEN.search(text))
    intent.half = "一半" in text or "压到原来的一半" in text
    intent.title = _title_of(text)
    intent.replacement = _replacement_of(text)
    intent.retro = bool(re.search(r"(老明信片|复古)", text))
    intent.edit = bool(EDIT_MARK.search(text) or intent.page or intent.shorten or intent.title or intent.replacement or intent.retro) and not intent.hold_journal and not intent.accept_edit
    intent.last_sight = bool(LAST_SIGHT.search(text))
    intent.deictic_stop = bool(DEICTIC_STOP.search(text))
    intent.observation = _observation_of(text)
    intent.keep_note_only = "只留旅行小记" in text or "先别放手账" in text or "只留作小记" in text or "先不放手账" in text
    intent.tokens = _tokens_of(text)
    intent.missing_time = bool(re.search(r"(往后挪挪|往后挪|挪挪|再晚些|再晚一点)", text)) and not re.search(
        r"(\d{1,2}:\d{2}|\d{1,2}\s*点|[零一二两三四五六七八九十]{1,3}\s*点|半小时|钟头|小时|一刻|九十分钟)", text
    )
    help_only = bool(ASK_HELP.search(text)) and not re.search(r"(改到|挪到|往后挪|推迟|延后)", text)
    intent.chat = bool(CHAT_MARK.search(text) or NEGATE_FINISH.search(text) or help_only or intent.hold_plan and not intent.edit)

    if intent.generate and not help_only:
        intent.route = "generate"
    elif intent.decide:
        intent.route = "decide"
    elif intent.finish or intent.include or intent.revoke:
        if intent.finish and intent.include:
            intent.route = "finish_include"
        elif intent.finish:
            intent.route = "complete"
        elif intent.include:
            intent.route = "join"
        else:
            intent.route = "omit"
    elif intent.correct:
        intent.route = "correct"
    elif intent.recall:
        intent.route = "recall"
    elif VAGUE_EDIT.search(text):
        intent.route = "ask"
        intent.ask = "edit"
    elif VAGUE_TARGET.search(text) and not intent.plan and not intent.edit:
        intent.route = "ask"
        intent.ask = "target"
    elif help_only:
        intent.route = "chat"
        intent.chat = True
    elif intent.chat and (CHAT_MARK.search(text) or NEGATE_FINISH.search(text) or intent.hold_plan):
        intent.route = "chat"
    elif intent.hold_journal and intent.plan:
        intent.route = "plan"
    elif intent.plan and intent.edit:
        intent.route = "mixed"
    elif intent.edit:
        if intent.page and intent.page > 6:
            intent.route = "ask"
            intent.ask = "page"
        else:
            intent.route = "patch"
    elif intent.plan:
        if intent.missing_time:
            intent.route = "ask"
            intent.ask = "time"
        else:
            intent.route = "plan"
    elif re.search(r"(撤销上次手账修改|撤销这次改稿|撤销手账修改|撤销刚才对手账的修改|撤销刚才的手账|帮我恢复|修改前的版本)", text):
        intent.route = "undo_patch"
    elif re.search(r"(记下这句|帮我记下|分开记|先记下来|收进手账素材|替我收进)", text):
        intent.route = "record"
    elif intent.chat:
        intent.route = "chat"
    else:
        intent.route = "none"
    return intent


def companion_route(spoken: str) -> str:
    route = parse_intent(spoken).route
    if route == "finish_include":
        return "join"
    return route
