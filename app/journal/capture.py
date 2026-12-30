"""随行记录。模型判断本轮要不要写入旅行记忆，quote 必须是用户原话。"""
import json  # 解析模型 JSON
import re  # 去掉围栏
import uuid  # 操作号

from app.ai.gateway import execute  # 走现有网关
from app.journal.moments import GENERATE_MARK, SENSITIVE, capture_enabled, record_quotes, split_quotes  # 原话拆分和入库
from app.services.trips import TripError  # 额度失败时改走本地判断

CAPTURE_SYSTEM = """你是随行记录员。只根据用户本轮原话判断要不要写入这趟旅行的手账记忆。
只输出 JSON：{"record":true或false,"quotes":["逐字原句"]}。
规则：
1. quotes 必须是用户本轮原话里的连续片段，保留否定和语气，不要改写。
2. 寒暄、问路、问天气、问车次费用、改行程、预订、生成手账这类请求不要记。
3. 「苏州河很美」这种评价要记。想去、推荐、攻略、预计到达不等于已经发生，不要记。
4. 不要摘取助手回答，不要编造没说过的地点、天气或情绪。
5. 用户说「别记」时 record 为 false。
"""

SKIP_CHAT = re.compile(
    r"(几点|车次|多少钱|费用|天气|怎么走|怎么去|在哪|导航|附近有什么|帮我安排|预订|下单|别记|不要记|行程推荐|路线推荐|景点推荐)"
)
PLAN_ONLY = re.compile(r"(想去|打算|推荐|攻略|预计到达|明天去|行程推荐|路线推荐)")
QUERY_OR_CONTROL = re.compile(
    r"^(?:行程|路线|旅行|旅游|计划|安排|推荐|攻略|景点|美食|酒店|火车|高铁|车票|手账|记录|预算|日期|时间|"
    r"你好|您好|嗨|在吗|谢谢|好的|可以|确认|取消|算了)[。.!！?？~～\s]*$|"
    r"(?:给我|来点|来些|推荐|建议|有什么|看看|说说).{0,10}(?:推荐|建议|路线|行程|景点|攻略|美食)|"
    r"(?:行程|路线|景点|美食).{0,2}(?:推荐|建议|是什么|有哪些)|"
    r"(?:你知道|还记得).{0,10}(?:行程|几号|几月几|哪天|去哪)"
)
EXPERIENCE = re.compile(r"(很美|去了|走到|走了|坐了|坐了一会儿|吃了|喝了|看见|看到|买了|翻到|发呆|后来|风很|喜欢|讨厌|觉得)")
CONTROL = re.compile(
    r"(改到|改成|挪到|往后挪|往后挪挪|往后推|放晚|再晚些|推迟|延后|晚半小时|顺一个钟头|顺一个小时|写短|精简|压到|压短|收一收|收短|标题改|"
    r"第[一二三四五六七八九十\d]+页|第二张|先别改|先别动|先不要动|不要动|不要写|别写这段|"
    r"撤销|换回来|原来的好|帮我恢复|修改前的版本|做成.?本手账|做本手账|做一本手账|生成手账|生成这次旅行|"
    r"行程先不改|手账用新的|怎么改|只是问问|先讲一下|从哪里点|先别放|从手账|移出|拿掉|去掉|撤出来|退出手账|"
    r"不要记|别记|不要记录|不用替我记录|不用生成背景|帮我记进|记下这句话|记下这句|帮我记下|先记下来|分开记|手账素材|"
    r"纸张风格|各一页|每天一页|写进手账|收进手账|收进去|留点位置|算我完成|标一下完成|任务做完|任务完成了|做完了|"
    r"把手账改|给我改了|给我看原话|为什么写到|原话怎么说|原话是什么|不要动计划|还没决定|只留旅行小记|只留作小记|太密|留住|这句一起|"
    r"用进这本手账|别再把|还没做完|先别算完成|也别帮我记|写错了|先作废|不调整了|我采纳|"
    r"放进手账|放进这本|重新做一本|重新排一下|也可以放进|只撤|再排一本|挑战完成)"
)


def is_control_speech(text: str) -> bool:
    """作用：判断这一句是操作指令，而不是可写入的经历。
    输入：text。
    输出：是指令为真。带经历的句子即使夹着「记」也不整句判指令。
    """
    spoken = (text or "").strip()
    if not spoken:
        return False
    if re.fullmatch(r"(确认|重做|撤销|取消)[。.!！]?", spoken):
        return True
    if QUERY_OR_CONTROL.search(spoken) and not EXPERIENCE.search(spoken):
        return True
    if spoken.endswith(("吗", "呢", "？", "?")):
        return True
    if (CONTROL.search(spoken) or GENERATE_MARK.search(spoken)) and not EXPERIENCE.search(spoken):
        return True
    if re.search(r"(改到|改成|挪到|调成|排在|放到|跟着改|一刻钟|打勾|过关|加进手账|撤出来|改名为|换成)", spoken):
        return True
    if re.search(r"^把这[两几\d]+天", spoken):
        return True
    return False


async def capture_chat(runtime, owner_id, trip_id, spoken: str, source_id="") -> dict:
    """作用：从本轮对话里抽出可写入的原话并入库。
    输入：runtime、owner_id、trip_id、spoken、来源编号。
    输出：新增记忆。没有可记内容时 items 为空。
    """
    text = (spoken or "").strip()
    if not text or "别记" in text or "不要记" in text or "别帮我记" in text or "先别存" in text:
        return {"items": [], "captured": False}
    if is_control_speech(text) and not EXPERIENCE.search(text):
        return {"items": [], "captured": False}
    if not capture_enabled(runtime, owner_id, trip_id):
        return {"items": [], "captured": False}
    quotes = await _decide(runtime, owner_id, text)
    if not quotes:
        return {"items": [], "captured": False}
    saved = record_quotes(runtime, owner_id, trip_id, quotes, source="chat", source_id=source_id)
    saved["captured"] = bool(saved.get("items"))
    return saved


def local_capture(spoken: str) -> list[str]:
    """作用：模型不可用时的本地判断。只收像经历的原话。
    输入：spoken。
    输出：原话列表。
    """
    text = (spoken or "").strip()
    if not text:
        return []
    if re.search(r"(别记|不要记|别帮我记|先别存|随口说的|先别算完成)", text):
        return []
    from app.journal.validate import carried_fact, speech_profile

    profile = speech_profile(text)
    wants_record = bool(profile.get("record") or profile.get("include") or re.search(r"(收进手账素材|替我收进|这段也收进)", text))
    if carried_fact(text) and not wants_record:
        return []
    if profile.get("consult") or profile.get("quote") or (is_control_speech(text) and not EXPERIENCE.search(text)):
        return []
    if SKIP_CHAT.search(text) and not EXPERIENCE.search(text):
        return []
    if PLAN_ONLY.search(text) and not EXPERIENCE.search(text):
        return []
    if text.endswith(("吗", "呢", "？", "?")) and not EXPERIENCE.search(text):
        return []
    quotes = []
    for item in split_quotes(spoken or ""):
        fact = _fact_clause(item)
        if not fact:
            continue
        if SKIP_CHAT.search(fact) and not EXPERIENCE.search(fact):
            continue
        if PLAN_ONLY.search(fact) and not EXPERIENCE.search(fact):
            continue
        if SENSITIVE.search(fact):
            continue
        quotes.append(fact if fact in (spoken or "") else item)
    return quotes


def _fact_clause(item: str) -> str:
    """作用：从一句里剥掉记录/生成尾巴，只留可引用事实。
    输入：item。
    输出：事实原话。整句是指令时为空。
    """
    text = GENERATE_MARK.sub("", item or "")
    text = re.sub(r"(先记下来|帮我记下|记下这句话|记下这句|帮我分开记|然后用它|再帮我)", "", text)
    kept = []
    for piece in re.split(r"[，,]", text):
        bit = piece.strip("。！？!? ")
        if not bit or is_control_speech(bit):
            continue
        kept.append(bit)
    fact = "，".join(kept).strip("，,。！？!? ")
    if not fact or is_control_speech(fact):
        return ""
    return fact


async def _decide(runtime, owner_id, spoken: str) -> list[str]:
    """作用：先问模型，解析失败则本地判断。quote 必须出现在原话里。
    输入：runtime、owner_id、spoken。
    输出：可入库原话。
    """
    parsed = None
    try:
        model = await execute(
            runtime,
            owner_id,
            {
                "task": "journal",
                "operation": "plan" if len(spoken) > 80 else "short",
                "operation_id": f"journal-capture-{uuid.uuid4().hex}",
                "text": f"【本轮】{spoken}",
                "system": CAPTURE_SYSTEM,
                "max_tokens": 400,
                "allowed_ids": [],
                "root_run_id": uuid.uuid4(),
            },
        )
        blob = ""
        if model.get("status") == "ok" and model.get("output"):
            blob = str(model["output"].get("text") or "")
        parsed = _parse(blob, spoken)
    except TripError:
        parsed = None
    if parsed is None:
        return local_capture(spoken)
    return parsed


def _parse(blob: str, spoken: str) -> list[str] | None:
    """作用：校验模型给出的 quotes 都是本轮原话片段。
    输入：blob、spoken。
    输出：原话列表。无法解析时为空，表示改走本地。
    """
    data = _json(blob)
    if data is None:
        return None
    if data.get("record") is False:
        return []
    quotes = []
    for item in data.get("quotes") or []:
        quote = str(item).strip()
        if not quote or quote not in spoken:
            continue
        if SENSITIVE.search(quote) or is_control_speech(quote):
            continue
        quotes.append(quote if re.search(r"[。！？]$", quote) else quote)
    if data.get("record") is True and not quotes:
        return local_capture(spoken)
    return quotes


def _json(blob: str) -> dict | None:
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
