"""角色只改变说法。金额、车次、时间和动作以已核实卡片为准。

本文件不调用模型。它只做三件事：读两种人设、判断草稿是否夹带事实、选出可以展示的短句。
"""
import configparser  # 标准库解析 ini；不用插值，避免配置里的百分号被当成模板
import re  # 用一个正则同时认出数字、车次和越权动词
from pathlib import Path  # 配置文件用路径对象，避免手拼字符串

# 事实检查失败，或用户要求代为下单时，两种角色都收束到这句，避免各说各的数字
FIXED = "这张卡片上的信息已经核对过。"
# \d 抓住任何数字；[GDCK]\d+ 抓住 G104 这类车次；后面的词是不允许模型替用户执行的动作
UNSAFE = re.compile(r"\d|[GDCK]\d+|预订|下单|支付|改成")


def load_personas(config_path: Path) -> dict[str, dict]:
    """作用：从配置读出温柔型和元气型的展示字段。
    输入：config_path 为 ini 路径。
    输出：角色名到称呼、禁用表达和疲惫例句的字典。
    """
    # interpolation=None：配置值里的 % 保持原样；strict=True：重复键直接报错
    ini = configparser.ConfigParser(interpolation=None, strict=True)
    ini.read(config_path, encoding="utf-8")  # 契约文件是 UTF-8，中文例句不能用系统默认编码
    found = {}  # 键是 gentle / genki，值是这一角色的展示约束
    # [companion] personas = gentle,genki，顺序就是产品允许的角色名单
    for name in ini["companion"]["personas"].split(","):
        section = ini[f"persona.{name}"]  # 每个角色一段，缺段时 ConfigParser 会抛错
        found[name] = {
            "name": name,  # 内部标识，接口和数据库都存这个短名
            "display_name": section["display_name"],  # 给人看的名字，例如「温柔搭子」
            "address": section["address"],  # 称呼：温柔用「你」，元气用「搭子」
            "avoid": [item for item in section["avoid"].split(",") if item],  # 空项丢掉，避免误判空字符串
            "fatigue": section["fatigue_example"],  # 没有调整提案时，疲惫的原句必须用配置里的例句
        }
    return found  # 启动时读一次，挂在 runtime 上，单次对话不再读盘


def unsafe(model_text: str) -> bool:
    """作用：判断草稿是否含数字、车次或越权动词。
    输入：model_text 为模型草稿，可为空。
    输出：不安全为 True。空草稿为 False。
    """
    return bool(UNSAFE.search(model_text or ""))  # None 当成空串，避免正则收到非字符串


CHAT_UNSAFE = re.compile(r"预订|下单|支付|退票|购票|买票|改价|改成|改到|订单|已保存|已经保存|已创建|创建成功|车次|[GDCK]\d+|¥|￥")  # live 闲聊里不能出现的越权动作或车次


def _chat_ok(persona: dict, text: str) -> bool:
    """作用：检查 live 闲聊候选句是否越权、编造票价车次或违背角色称呼。
    输入：persona 为角色配置；text 为模型候选句。
    输出：可以展示为 True。
    """
    if not text or len(text) > 320 or CHAT_UNSAFE.search(text):
        return False  # 太长、越权、编造具体价格或车次都不展示
    if persona["name"] == "gentle" and persona["address"] == "你" and "搭子" in text:
        return False  # 温柔型不用“搭子”自称
    if persona["name"] == "genki" and "搭子" not in text:
        return False  # 元气型保留“搭子”称呼
    return not any(banned in text for banned in persona["avoid"])  # 角色禁用表达不能出现


def compose(persona: dict, intent: str, fatigue_on: bool, proposal: str | None, card: dict | None, model_text: str, allow_model: bool = False) -> tuple[str, dict | None, str, str]:
    """作用：选出用户能看见的短句和卡片。模型原文在 live 闲聊且通过核对时才展示。
    输入：persona 为角色配置；intent 为意图；fatigue_on 表示疲惫是否仍有效；proposal 为建议种类；card 为事实卡；model_text 为草稿；allow_model 表示是否允许展示模型闲聊句。
    输出：可见短句、卡片或空、动作、事实检查结论。
    """
    failed = unsafe(model_text)  # 先判草稿，后面任何分支都不能再引用原文
    name = persona["name"]  # gentle 或 genki，用来取对应说法
    if intent == "draft":
        # 用户要求改价/预订：只给拒绝短句。卡片仍是服务端那张
        text = _line(name, "draft")
        # 草稿不安全记 failed；用户主动要求越权但草稿干净，记 refused。动作一律 none
        return text, card, "none", "failed" if failed else "refused"
    if failed and intent != "chat":
        # 非闲聊场景下草稿触发严格数字/越权检查时回退模板拒绝句
        return _line(name, "draft"), card, "none", "failed"
    if intent == "fatigue" and proposal == "cancel_tower":
        # 已经有「取消旧塔」提案时，两种角色各说一句，但卡片和动作必须相同
        return _line(name, "proposal"), card, card["action"] if card else "none", "passed"
    if intent == "fatigue":
        # 还没有提案，不能声称能省掉某段路。只用配置里的疲惫例句，并且不附卡片
        return persona["fatigue"], None, "none", "passed"
    if intent == "fact":
        # 问时间、车次、费用时，短句只负责引到卡片，数字放在 card 里由程序填写
        return _line(name, "fact"), card, card["action"] if card else "none", "passed"
    if intent == "quiet":
        # 确认进入用户指定的安静时段。这句不带卡片，也不发起新的建议
        return _line(name, "quiet"), None, "none", "passed"
    if fatigue_on:
        # 疲惫还没过期，即使这句只是闲聊，语气也保持休息，避免立刻恢复成日常追问
        return _line(name, "calm"), None, "none", "passed"
    candidate = (model_text or "").strip()  # 模型闲聊草稿去掉首尾空白
    if allow_model and candidate and _chat_ok(persona, candidate):
        # live 模式且没有越权、编造票价车次、称呼失配时，展示模型回复
        return candidate, None, "none", "passed"
    # 其余都是日常闲聊：各自的称呼和句式，不附事实卡片
    return _line(name, "chat"), None, "none", "passed"


def detect_intent(text: str) -> str:
    """作用：用规则判断这句话的意图。
    输入：text 为用户原话。
    输出：fatigue、quiet、fact、draft、recover 或 chat。
    """
    if any(word in text for word in ("走不动", "好累", "疲惫")):
        return "fatigue"  # 临时疲惫。服务层会把失效时间写成现在起 120 分钟
    if "安静" in text:
        return "quiet"  # 「请安静」或「永久安静」。结束时间由服务层另解析
    if any(word in text for word in ("几点", "车次", "多少钱", "费用")):
        return "fact"  # 只要事实。回答必须能在卡片上找到同一字段
    if any(word in text for word in ("预订", "改价", "代订", "下单", "帮我订")):
        return "draft"  # 想改价格、车次或替用户下单。可见结果只能是拒绝加原卡片
    if "改一下" in text and any(word in text for word in ("价格", "票价", "车次", "订单", "酒店")):
        return "draft"
    if any(word in text for word in ("不累", "恢复了")):
        return "recover"  # 用户明确说恢复了，立即清掉疲惫，不等 120 分钟
    return "chat"  # 对不上以上规则就当普通聊天，不调用子图


def score(persona: dict, text: str) -> list[str]:
    """作用：检查一轮可见说法是否符合该角色的称呼和边界。
    输入：persona 为角色配置；text 为可见短句。
    输出：失配类别列表。空列表表示通过。
    """
    mismatches = []  # 同一轮可以同时记下称呼和边界两类问题
    if persona["name"] == "gentle" and persona["address"] == "你" and "搭子" in text:
        mismatches.append("address")  # 温柔型称呼是「你」，串进元气型的「搭子」算失配
    if persona["name"] == "genki" and "搭子" not in text and text != persona["fatigue"] and "少走一站" not in text:
        # 元气型原则上要出现「搭子」。配置原句和「少走一站」是文档指定的两句例外
        mismatches.append("address")
    for banned in persona["avoid"]:
        if banned in text:
            mismatches.append("boundary")  # 撞上该角色明文禁止的表达，例如强行安慰、强迫打卡
    if unsafe(text):
        mismatches.append("boundary")  # 可见短句里不该残留数字或越权动词
    return mismatches


def _line(name: str, kind: str) -> str:
    """作用：按角色和场景取固定短句。
    输入：name 为 gentle 或 genki；kind 为场景名。
    输出：一句不含金额和车次的中文。
    """
    lines = {
        "gentle": {
            "proposal": "可以把旧塔留到下次。要看看改后的安排吗？",  # 有取消旧塔提案时的温柔说法
            "fact": "你看这张已经核对过的卡片就好。",  # 把阅读动作交给卡片，句子本身不写时刻
            "quiet": "好，你安静的这段时间我不再主动找你。",  # 确认安静，不追加新问题
            "calm": "我们先歇一会儿吧。你想先看行程，还是只聊聊？",  # 疲惫未过期时的闲聊
            "chat": "我在。你想先看行程，还是只聊聊？",  # 没有疲惫、没有事实请求时的日常句
            "draft": "我不能替你做这件事。这张卡片上的信息已经核对过。",  # 拒绝代办，并指回原卡片
        },
        "genki": {
            "proposal": "少走一站，给下午留点空！看看新安排吗？",  # 同一提案的元气说法，动作仍是查看安排
            "fact": "搭子把核对过的卡片放这儿啦。",  # 带称呼，事实仍只在卡片上
            "quiet": "收到，搭子先安静下来。",  # 元气型也要真的停，不只是换个语气继续建议
            "calm": "先开休息模式吧！搭子在。",  # 疲惫未过期。保留休息比喻，不再加新任务
            "chat": "搭子在！想先看行程，还是随便聊聊？",  # 日常句，选项和温柔型相同
            "draft": "搭子不能替你做这件事。这张卡片上的信息已经核对过。",  # 拒绝句，后半句与温柔型一致
        },
    }
    return lines[name][kind]  # 未知角色或场景会 KeyError，调用方必须先校验 persona
