"""聊天工具循环。模型只返回一次调用或一句短文，后端按顺序执行。"""
import json
import re
import uuid

from app.ai.gateway import execute
from app.journal.capture import EXPERIENCE, is_control_speech, local_capture
from app.journal.moments import GENERATE_MARK, capture_enabled, recall_moments
from app.journal.tools import CHAT_PROMPT, allowed_tools, dispatch
from app.services.trips import TripError

WHY = re.compile(r"(为什么这么写|为何这么写|为什么写到|给我看原话|行程依据)")


def fixture_reply(blob: str) -> dict:
    """作用：夹具按工具循环回放一次调用或短文。
    输入：blob 为循环发给模型的 JSON。
    输出：call 或 text。
    """
    packet = {}
    try:
        packet = json.loads(blob)
    except json.JSONDecodeError:
        packet = {}
    messages = packet.get("messages") if isinstance(packet.get("messages"), list) else []
    tools = packet.get("tools") if isinstance(packet.get("tools"), list) else []
    spoken = ""
    for item in messages:
        if item.get("role") == "user":
            spoken = str(item.get("text") or "")
    ctx = {
        "text": spoken,
        "allow_capture": bool(packet.get("recording", True)),
        "may_generate": bool(packet.get("may_generate")),
    }
    return _local_reply(messages, tools, ctx)


async def run_journal_turn(runtime, owner_id, trip_id, spoken: str, key: str) -> dict:
    """作用：对本轮用户话跑手账工具循环。先记录，再按需生成。
    输入：runtime、归属、行程、原话、幂等键。
    输出：action、journal、tool_trace、text。无需处理时 action 为空。
    """
    text = (spoken or "").strip()
    if not text:
        return {}
    if (is_control_speech(text) or any(word in text for word in ("行程", "路线", "推荐", "攻略")) and len(text) <= 12) and not (
        EXPERIENCE.search(text) or GENERATE_MARK.search(text) or WHY.search(text)
    ):
        return {}
    allow_capture = capture_enabled(runtime, owner_id, trip_id)
    may_generate = bool(GENERATE_MARK.search(text))
    ctx = {
        "text": text,
        "source_id": key,
        "generate_key": f"{key}-book",
        "allow_capture": allow_capture,
        "may_generate": may_generate,
        "pin": False,
    }
    messages = [{"role": "user", "text": text}]
    trace = []
    recorded = None
    generated = None
    recalled = None
    logged = False
    for step in range(6):
        tools = [name for name in allowed_tools(allow_capture, may_generate) if not (logged and name == "journal_record")]
        reply = await _respond(runtime, owner_id, messages, tools, ctx)
        if "call" not in reply:
            break
        call = reply["call"]
        name = str(call.get("name") or "")
        arguments = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
        if name not in tools:
            break
        try:
            result = await dispatch(runtime, owner_id, trip_id, name, arguments, ctx)
        except (TripError, ValueError, PermissionError) as exc:
            messages.append({"role": "tool", "name": name, "result": {"state": "invalid", "message": str(getattr(exc, "code", exc))}})
            continue
        public = _public_result(name, result)
        trace.append({"name": name, "arguments": arguments, "result": public})
        messages.append({"role": "assistant", "call": {"id": call.get("id") or f"c{step+1}", "name": name, "arguments": arguments}})
        messages.append({"role": "tool", "id": call.get("id") or f"c{step+1}", "result": public})
        if name == "journal_record":
            logged = True
            recorded = result
        elif name == "journal_recall":
            recalled = result
        elif name == "journal_generate":
            generated = result
            break
    if not trace:
        return await _fallback(runtime, owner_id, trip_id, text, key, allow_capture, may_generate)
    if generated and generated.get("state") == "ready":
        return {
            "action": "journal.generate",
            "text": f"手账已排好，共 {generated.get('page_count') or 0} 页。",
            "journal": {
                "journal_id": generated.get("journal_id"),
                "book": generated.get("book"),
                "captured": {"items": _quotes_for(runtime, owner_id, trip_id, recorded or {"items": []})},
            },
            "tool_trace": trace,
            "client_event": {"type": "journal.open", "book": generated.get("book")},
        }
    if recorded and recorded.get("items"):
        quotes = _quotes_for(runtime, owner_id, trip_id, recorded)
        return {
            "action": "journal.record",
            "journal": {**recorded, "items": quotes, "captured": True},
            "tool_trace": trace,
        }
    if recalled and WHY.search(text):
        return {"action": "journal.recall", "journal": recalled, "tool_trace": trace}
    if recorded:
        return {"action": "journal.record", "journal": recorded, "tool_trace": trace}
    return {"tool_trace": trace} if trace else {}


async def _respond(runtime, owner_id, messages, tools, ctx) -> dict:
    """作用：问聊天模型要一次工具调用或一句短文。
    输入：runtime、归属、消息、可用工具、上下文。
    输出：{"call":...} 或 {"text":...}。
    """
    packet = {
        "recording": ctx.get("allow_capture"),
        "may_generate": ctx.get("may_generate"),
        "tools": tools,
        "messages": messages,
    }
    try:
        model = await execute(
            runtime,
            owner_id,
            {
                "task": "chat",
                "operation": "plan",
                "operation_id": f"journal-loop-{uuid.uuid4().hex}",
                "text": json.dumps(packet, ensure_ascii=False),
                "system": CHAT_PROMPT,
                "max_tokens": 800,
                "allowed_ids": [],
                "root_run_id": uuid.uuid4(),
            },
        )
        blob = ""
        if model.get("status") == "ok" and model.get("output"):
            blob = str(model["output"].get("text") or "")
        parsed = _parse_reply(blob)
        if parsed:
            return parsed
    except TripError:
        pass
    return _local_reply(messages, tools, ctx)


def _local_reply(messages, tools, ctx) -> dict:
    """作用：模型不可用时按本轮原话决定下一步。quote 仍取用户原文。
    输入：messages、tools、ctx。
    输出：调用或短文。
    """
    spoken = str(ctx.get("text") or "")
    tool_results = [item for item in messages if item.get("role") == "tool"]
    recorded = any(item.get("name") == "journal_record" or (isinstance(item.get("result"), dict) and item["result"].get("items")) for item in tool_results)
    if WHY.search(spoken) and "journal_recall" in tools and not tool_results:
        return {"call": {"id": "c1", "name": "journal_recall", "arguments": {"view": "timeline", "ids": [], "query": ""}}}
    if "别记" in spoken or "不要记" in spoken:
        return {"text": "这条先不记。"}
    if ("别写这段" in spoken or "不要写" in spoken or "这段别放" in spoken or "从手账" in spoken) and "journal_recall" in tools and not any(
        isinstance(item.get("result"), dict) and item["result"].get("view") == "manage" for item in tool_results
    ):
        return {"call": {"id": "c1", "name": "journal_recall", "arguments": {"view": "manage", "ids": [], "query": ""}}}
    if recorded or tool_results:
        manage = next((item.get("result") for item in tool_results if isinstance(item.get("result"), dict) and item["result"].get("view") == "manage"), None)
        if manage and "journal_record" in tools and not recorded:
            items = manage.get("items") or []
            target = items[-1]["id"] if items else ""
            version = items[-1]["version"] if items else 1
            quote = spoken if spoken in spoken else spoken
            if target:
                return {
                    "call": {
                        "id": "c2",
                        "name": "journal_record",
                        "arguments": {
                            "changes": [
                                {
                                    "action": "omit",
                                    "target": target,
                                    "expected_version": version,
                                    "node": "",
                                    "status": "experienced",
                                    "kind": "detail",
                                    "quote": spoken[:180],
                                }
                            ]
                        },
                    }
                }
        if ctx.get("may_generate") and "journal_generate" in tools:
            return {"call": {"id": "c2", "name": "journal_generate", "arguments": {"mode": "auto"}}}
        return {"text": "已记下。"}
    if ctx.get("allow_capture") and "journal_record" in tools:
        changes = _changes_from(spoken)
        if changes:
            return {"call": {"id": "c1", "name": "journal_record", "arguments": {"changes": changes}}}
    if ctx.get("may_generate") and "journal_generate" in tools:
        return {"call": {"id": "c1", "name": "journal_generate", "arguments": {"mode": "auto"}}}
    return {"text": ""}


def _changes_from(spoken: str) -> list[dict]:
    """作用：把本轮可保存原话收成 journal_record 参数。
    输入：spoken。
    输出：changes。
    """
    quotes = local_capture(spoken)
    changes = []
    for quote in quotes:
        piece = quote if quote in spoken else quote.rstrip("。")
        if piece not in spoken:
            continue
        status = "opinion" if any(word in piece for word in ("美", "觉得", "喜欢")) and not any(word in piece for word in ("去了", "走到", "坐了")) else "experienced"
        kind = "feeling" if status == "opinion" else "visit" if status == "experienced" else "detail"
        changes.append(
            {
                "action": "add",
                "target": "",
                "expected_version": 0,
                "node": "",
                "status": status,
                "kind": kind,
                "quote": piece if piece in spoken else quote,
            }
        )
    return changes


def _parse_reply(blob: str) -> dict | None:
    """作用：从模型输出取出 call 或 text。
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
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("call"), dict) and data["call"].get("name"):
        return {"call": data["call"]}
    if isinstance(data.get("text"), str):
        return {"text": data["text"]}
    return None


def _public_result(name: str, result: dict) -> dict:
    """作用：工具回执去掉原话，生成结果只留页数。
    输入：name、result。
    输出：可回给模型的短回执。
    """
    if name == "journal_generate":
        return {"state": result.get("state"), "page_count": result.get("page_count"), "revision": result.get("revision")}
    if name == "journal_record":
        return {
            "revision": result.get("revision"),
            "items": [{"id": item.get("id"), "version": item.get("version"), "action": item.get("action")} for item in result.get("items") or []],
        }
    return {"revision": result.get("revision"), "view": result.get("view"), "items": result.get("items") or []}


def _quotes_for(runtime, owner_id, trip_id, recorded: dict) -> list[dict]:
    """作用：提示条需要原话，按编号回取。
    输入：runtime、归属、行程、记录结果。
    输出：带 quote 的条目。
    """
    ids = [item.get("id") for item in recorded.get("items") or [] if item.get("id")]
    if not ids:
        return recorded.get("items") or []
    recalled = recall_moments(runtime, owner_id, trip_id, view="details", ids=ids)
    by_id = {item["id"]: item for item in recalled["items"]}
    out = []
    for item in recorded.get("items") or []:
        found = by_id.get(item.get("id")) or {}
        out.append({**item, "quote": found.get("quote") or item.get("quote") or ""})
    return out


async def _fallback(runtime, owner_id, trip_id, spoken, key, allow_capture, may_generate) -> dict:
    """作用：模型没有发起工具时，仍按原话做一次本地记录或生成。
    输入：runtime、归属、行程、原话、键、开关。
    输出：与循环相同的附加字段。
    """
    from app.journal.book import generate_book
    from app.journal.capture import capture_chat

    captured = {"items": [], "captured": False}
    if allow_capture:
        captured = await capture_chat(runtime, owner_id, trip_id, spoken, source_id=key)
    if may_generate:
        journal = await generate_book(runtime, owner_id, trip_id, f"{key}-book", {"text": spoken, "may_generate": True, "record_spoken": False})
        return {"action": "journal.generate", "journal": {"journal_id": journal["journal_id"], "book": journal.get("book"), "captured": captured}}
    if captured.get("captured"):
        return {"action": "journal.record", "journal": captured}
    return {}
