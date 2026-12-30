"""统一 Agent 的模型适配器。

支持三类模型实现：
- scripted：测试注入的模拟模型工具调用序列，验证完整决策链（不依赖关键词路由）。
- fixture：隔离环境的确定性模拟模型，仍以工具调用形式进入服务端校验。
- live：复用现有 ToolTransport/Gateway 的额度、账本、单轮步数和去重控制。
"""
from __future__ import annotations

import json
import os
import re
import uuid
from typing import Callable


def tool_call(name: str, arguments: dict | None = None, call_id: str | None = None) -> dict:
    """构造一条 OpenAI 风格的 assistant tool_call 消息。"""
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call_id or f"call_{uuid.uuid4().hex[:10]}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments or {}, ensure_ascii=False)},
            }
        ],
    }


def tool_calls(*calls: tuple[str, dict]) -> dict:
    """构造同一轮多条并行业务工具调用，用于多意图请求。"""
    rows = []
    for index, (name, arguments) in enumerate(calls):
        rows.append(
            {
                "id": f"call_{uuid.uuid4().hex[:8]}_{index}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments or {}, ensure_ascii=False)},
            }
        )
    return {"role": "assistant", "content": None, "tool_calls": rows}


def final_message(text: str) -> dict:
    """构造最终自然语言回复。"""
    return {"role": "assistant", "content": str(text or "")}


class ScriptedAgentModel:
    """按脚本依次返回 assistant 消息，用于验证模型驱动完整决策链。

    脚本条目可以是 dict（assistant 消息）、可调用对象（接收 messages/tools 返回消息）
    或 None（表示模型不可用，触发有限异常降级）。
    """

    def __init__(self, script: list):
        self.script = list(script)
        self.calls: list[dict] = []

    def __call__(self, *, messages, tools):
        self.calls.append({"messages": messages, "tools": tools})
        if not self.script:
            raise RuntimeError("SCRIPT_EXHAUSTED")
        item = self.script.pop(0)
        if item is None:
            raise RuntimeError("MODEL_UNAVAILABLE")
        if callable(item):
            return item(messages=messages, tools=tools)
        return item


def _tool_rows(messages: list[dict]) -> list[dict]:
    rows = []
    for item in messages:
        if item.get("role") == "tool":
            try:
                rows.append(json.loads(str(item.get("content") or "{}")))
            except json.JSONDecodeError:
                rows.append({"status": "error", "text": ""})
    return rows


def _user_text(messages: list[dict]) -> str:
    for item in messages:
        if item.get("role") == "user":
            raw = str(item.get("content") or "")
            try:
                body = json.loads(raw)
                if isinstance(body, dict):
                    return str(body.get("text") or "")
            except json.JSONDecodeError:
                pass
            return raw
    return ""


class FixtureAgentModel:
    """fixture 档位的模拟模型：输出结构化工具调用，而不是让规则直接接管业务。

    真实决策链（校验、上下文补充、候选绑定、工作记忆和提案）仍由服务端执行。
    """

    def __call__(self, *, messages, tools):
        available = {item.get("function", {}).get("name") for item in tools if item.get("type") == "function"}
        results = _tool_rows(messages)
        if results:
            texts = [str(item.get("text") or "") for item in results if item.get("text")]
            reply = "\n".join(text for text in texts if text).strip() or "好的，已经处理。"
            if "finish" in available:
                return tool_call("finish", {"reply": reply})
            return final_message(reply)
        text = _user_text(messages)
        calls: list[tuple[str, dict]] = []
        # 这是模拟模型对用户语义的替身；业务执行不经过这些正则。
        if re.search(r"(火车|高铁|动车|车次|车票)", text) and "search_trains" in available:
            from datetime import datetime

            from zoneinfo import ZoneInfo

            today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
            origin = ""
            destination = ""
            route = re.search(r"从([\u4e00-\u9fff]{2,6}?)(?:到|去|至)([\u4e00-\u9fff]{2,6}?)(?:的|火车|高铁|动车|车票|$|[，,。\s])", text)
            if route:
                origin, destination = route.group(1), route.group(2)
            date = ""
            found = re.search(r"(\d{4}-\d{2}-\d{2})", text)
            if found:
                date = found.group(1)
            elif "明天" in text:
                from datetime import timedelta

                date = (today + timedelta(days=1)).isoformat()
            calls.append(("search_trains", {"origin": origin, "destination": destination, "date": date}))
        if re.search(r"(酒店|宾馆|民宿|客栈|住宿)", text) and "search_hotels" in available:
            city = ""
            match = re.search(r"(?:在|查|看看)?([\u4e00-\u9fff]{2,6}?)(?:的)?(?:酒店|宾馆|民宿|客栈|住宿)", text)
            if match:
                city = match.group(1)
                city = re.sub(r"^(?:帮我|查一下|查|看|找|想住|去)", "", city)
            calls.append(("search_hotels", {"city": city}))
        if re.search(r"(附近|周边|旁边)", text) and "search_nearby" in available:
            center = ""
            match = re.search(r"([\u4e00-\u9fff]{2,8}?)(?:附近|周边|旁边)", text)
            if match:
                center = match.group(1)
            radius = None
            found = re.search(r"(\d+)\s*(?:米|m)", text)
            if found:
                radius = int(found.group(1))
            calls.append(("search_nearby", {"center": center, "radius_m": radius}))
        if calls:
            if len(calls) == 1:
                return tool_call(calls[0][0], calls[0][1])
            return tool_calls(*calls)
        if "finish" in available:
            return tool_call("finish", {"reply": "我在。可以告诉我你的旅行想法，我会用工具帮你查证。"})
        return final_message("我在。可以告诉我你的旅行想法，我会用工具帮你查证。")


_COMPLEX_TASK_RE = re.compile(r"(另外|同时|然后|顺便|再查|还要|对比|整体|整天|重新规划|安排多天|比较多|并且)")
_TOOL_CUE_RE = re.compile(
    r"(火车|高铁|动车|车次|车票|车站|酒店|宾馆|民宿|客栈|住宿|入住|退房|天气|气温|下雨|"
    r"景点|附近|周边|旁边|路线|怎么走|怎么去|步行|距离|多远|打车|公交|地铁|"
    r"行程|活动|安排|规划|计划|攻略|推荐|目的地|去哪|哪儿|好玩|玩什么|吃什么|怎么玩|怎么逛|"
    r"旅游|旅行|周末|假期|玩[一两二三四五六七八九十\d]+天|[一两二三四五六七八九十\d]+日游|排一下|设计个?行程|"
    r"改到|改成|改期|挪到|推迟|延后|往后|加到|加上|加入|添加|删除|删掉|去掉|取消|换一批|换一些|换成|换掉|"
    r"确认|拒绝|手账|记录|记下|帮我记|备忘|奇遇|原话|素材|更正|预算|出发|到达|回程|住几晚|玩几天|"
    r"哪一?天|几点|日期|几号|哪天|几天|几个人|查一下|查查|查找|查询|帮我查|看看|找一下|选一|"
    r"第[一二三四五六七八九十\d]+|还有吗|换个|便宜|贵)"
)


def _needs_tool_capability(spoken: str, context: dict | None = None) -> bool:
    text = str(spoken or "")
    ctx = context or {}
    if ctx.get("tasks") or ctx.get("has_draft") or ctx.get("pending_suggestions") or ctx.get("pending_proposal"):
        return True
    if len(text) > 60:
        return True
    if _COMPLEX_TASK_RE.search(text):
        return True
    return bool(_TOOL_CUE_RE.search(text))


def select_agent_model(spoken: str, context: dict | None = None) -> str:
    """根据任务复杂度选择模型档位；实际可用模型仍受现有配置与授权约束。

    分配规则（经离线测试确定）：
    - 纯闲聊、无需调用旅行工具的短句：轻量模型（默认 qwen-flash，走现有网关 short 档）；
    - 需要查询/提案/手账/行程等工具，或多意图、长文本、已有活跃任务：强模型（默认 qwen-plus，走工具循环）。
    """
    text = str(spoken or "")
    if _needs_tool_capability(text, context):
        return (os.environ.get("TM_AGENT_MODEL_COMPLEX") or "qwen-plus").strip() or "qwen-plus"
    return (os.environ.get("TM_AGENT_MODEL_SIMPLE") or "qwen-flash").strip() or "qwen-flash"


class LightAgentModel:
    """轻量闲聊模型：走现有模型网关 short 档，不携带工具、不产生业务写入。"""

    def __init__(self, runtime, owner_id) -> None:
        self.runtime = runtime
        self.owner_id = owner_id

    async def __call__(self, *, messages, tools):
        from app.ai.gateway import execute

        text = _user_text(messages)
        system = (
            "你是 TripMate 的旅行助手。只做简洁自然的中文闲聊回复，2-3 句以内。"
            "不要编造车次、酒店、价格、库存、天气或营业时间；不要声称已经预订、下单、支付或修改正式行程。"
            "如果用户提到具体旅行需求，提示他可以说明目的地、日期或要办理的事情。"
        )
        result = await execute(
            self.runtime,
            self.owner_id,
            {
                "task": "chat",
                "operation": "short",
                "operation_id": f"agent-light-{uuid.uuid4().hex}",
                "text": text,
                "system": system,
                "max_tokens": 300,
                "allowed_ids": [],
                "root_run_id": uuid.uuid4(),
            },
        )
        if result.get("status") != "ok" or not result.get("output"):
            raise RuntimeError("LIGHT_MODEL_UNAVAILABLE")
        reply = str((result.get("output") or {}).get("text") or "").strip()
        if not reply:
            raise RuntimeError("LIGHT_MODEL_EMPTY")
        return final_message(reply)


def _live_model(runtime, spoken: str, context: dict | None = None, owner_id=None):
    model_name = select_agent_model(spoken, context)
    catalog_models = getattr(getattr(runtime, "catalog", None), "models", {}) or {}
    short_model = str(catalog_models.get("short") or "qwen-flash")
    if model_name == short_model and owner_id is not None:
        # 简单闲聊走现有网关 short 档（qwen-flash），沿用预算、追踪与传输层。
        return LightAgentModel(runtime, owner_id)
    if str(os.environ.get("TM_AGENT_LOOP_LIVE") or "") != "1":
        return None
    from app.agents.loop.limit import Denied, begin_turn
    from app.agents.loop.transport import live_ledger_path

    base = (os.environ.get("DASHSCOPE_BASE_URL") or "").strip()
    key = (os.environ.get("DASHSCOPE_API_KEY") or "").strip()
    ledger = live_ledger_path()
    product_mode = str(os.environ.get("TM_AGENT_LOOP_PRODUCT") or "") == "1"
    if model_name != "qwen-plus" or not base or not key or (ledger is None and not product_mode):
        return None
    thread = str((context or {}).get("thread_id") or "")
    turn = None
    if not product_mode:
        try:
            turn = begin_turn(ledger, thread=thread)
        except Denied:
            return None
    try:
        return _build_live_gateway(base, key, model_name, ledger if not product_mode else None, turn, thread, product=product_mode)
    except Exception:
        return None


def _build_live_gateway(base, key, model_name, ledger, turn, thread, *, product: bool = False):
    from app.agents.loop.gateway import Gateway
    from app.agents.loop.transport import ToolTransport

    try:
        budget = int(os.environ.get("TM_AGENT_LOOP_BUDGET") or "0")
    except ValueError:
        budget = 0
    per_turn = max(1, min(10, int(os.environ.get("TM_AGENT_MAX_STEPS") or "6")))
    transport = ToolTransport(
        base,
        key,
        model_name,
        ledger=ledger,
        turn=turn,
        thread=thread,
        per_turn=per_turn,
        total=min(18, max(0, budget)),
        product=product,
    )
    return Gateway(transport, enabled=True, limit=per_turn)


def resolve_agent_model(runtime, spoken: str, context: dict | None = None, *, owner_id=None):
    """作用：按运行环境选择模型适配器。返回 None 表示当前未配置/未授权，调用方可降级旧路由。"""
    injected = getattr(runtime, "agent_model", None)
    if injected is not None:
        return injected
    if str(os.environ.get("TM_COMPANION_LOOP_SIM") or "") == "1" or getattr(runtime, "profile", "fixture") != "live":
        return FixtureAgentModel()
    return _live_model(runtime, spoken, context, owner_id=owner_id)
