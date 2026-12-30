"""独立工具传输。默认关闭，预算为 0。不改现有 /turns 网关的 action/text/refs 路径。"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.agents.loop.limit import Denied, reserve
from app.core.net import transmit


def loop_enabled() -> bool:
    return str(os.environ.get("TM_AGENT_LOOP") or "") == "1"


def live_budget() -> int:
    if str(os.environ.get("TM_AGENT_LOOP_LIVE") or "") != "1":
        return 0
    try:
        return max(0, int(os.environ.get("TM_AGENT_LOOP_BUDGET") or "0"))
    except ValueError:
        return 0


def live_ledger_path() -> Path | None:
    raw = str(os.environ.get("TM_AGENT_LOOP_LEDGER_DB") or "").strip()
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_absolute() else None


def live_attempt_log() -> Path | None:
    raw = str(os.environ.get("TM_LIVE_ATTEMPT_LOG") or "").strip()
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_absolute() else None


_BANNED_KEYS = {"password", "token", "secret", "api_key", "authorization", "cookie", "owner_id", "user_id", "email", "phone", "raw"}


def _safe(value):
    """Keep only sanitized model input fields; drop credentials/raw provider payloads."""
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items() if str(k).lower() not in _BANNED_KEYS}
    if isinstance(value, list):
        return [_safe(v) for v in value]
    return value


def sanitize_messages(messages: list[dict], tools: list[dict]) -> tuple[list[dict], dict]:
    """Rebuild the outbound payload from known message roles and sanitized JSON fields."""
    clean = []
    for item in messages:
        role = item.get("role")
        if role == "system":
            clean.append({"role": "system", "content": str(item.get("content") or "")})
        elif role == "user":
            try:
                body = json.loads(str(item.get("content") or "{}"))
            except json.JSONDecodeError:
                raise RuntimeError("BAD_PAYLOAD") from None
            if not isinstance(body, dict):
                raise RuntimeError("BAD_PAYLOAD")
            allowed = {"text": str(body.get("text") or ""), "focus": _safe(body.get("focus") or {})}
            clean.append({"role": "user", "content": json.dumps(allowed, ensure_ascii=False, separators=(",", ":"))})
        elif role == "assistant":
            calls = []
            for call in item.get("tool_calls") or []:
                fn = call.get("function") or {}
                calls.append(
                    {
                        "id": str(call.get("id") or ""),
                        "type": "function",
                        "function": {"name": str(fn.get("name") or ""), "arguments": str(fn.get("arguments") or "{}")},
                    }
                )
            clean.append({"role": "assistant", "content": None, "tool_calls": calls})
        elif role == "tool":
            try:
                receipt = json.loads(str(item.get("content") or "{}"))
            except json.JSONDecodeError:
                raise RuntimeError("BAD_PAYLOAD") from None
            clean.append(
                {
                    "role": "tool",
                    "tool_call_id": str(item.get("tool_call_id") or ""),
                    "content": json.dumps(_safe(receipt), ensure_ascii=False, separators=(",", ":")),
                }
            )
        else:
            raise RuntimeError("BAD_PAYLOAD")
    safe_tools = [{"type": "function", "function": {"name": t["function"]["name"], "description": t["function"]["description"], "parameters": _safe(t["function"]["parameters"])}} for t in tools]
    audit = {
        "roles": [m["role"] for m in clean],
        "user_text": next((json.loads(m["content"]).get("text", "") for m in clean if m["role"] == "user"), ""),
        "user_keys": sorted(next((json.loads(m["content"]).keys() for m in clean if m["role"] == "user"), [])),
        "tool_names": [t["function"]["name"] for t in safe_tools],
        "receipt_keys": [sorted(json.loads(m["content"]).keys()) for m in clean if m["role"] == "tool"],
        "dropped_sensitive_keys": sorted({k for item in messages for k in (item.keys() if isinstance(item, dict) else []) if str(k).lower() in _BANNED_KEYS}),
        "field_allowlist": ["role", "text", "focus", "tool_calls", "tool_call_id", "receipt"],
        "contains_credentials": False,
    }
    return clean, audit


class ToolTransport:
    """保留 tools、tool_calls、tool_call_id 和 finish_reason。不自动重试。"""

    def __init__(self, base_url: str, api_key: str, model: str, *, ledger=None, turn: int | None = None, thread: str = "", per_turn: int = 6, total: int = 18, product: bool = False):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.calls = 0
        self.last_usage = None
        self.ledger = ledger
        self.turn = turn
        self.thread = thread
        self.per_turn = per_turn
        self.total = total
        self.product = bool(product)
        self.attempts: list[dict] = []

    def _record(self, row: dict) -> None:
        self.attempts.append(row)
        path = live_attempt_log()
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

    def __call__(self, *, messages, tools):
        if not loop_enabled() or (not self.product and live_budget() <= 0):
            raise RuntimeError("PROVIDER_DISABLED_OR_BUDGET")
        if self.model != "qwen-plus":
            raise RuntimeError("MODEL_OUT_OF_SCOPE")
        if not self.product and (self.ledger is None or self.turn is None):
            raise RuntimeError("LEDGER_REQUIRED")
        if self.calls >= self.per_turn:
            raise Denied("turn limit")
        step = self.calls + 1
        if self.product:
            ordinal = step
        else:
            try:
                ordinal = reserve(self.ledger, turn=self.turn, step=step, model=self.model, authorized=True, per_turn=self.per_turn, total=self.total)
            except Denied:
                self._record({"turn": self.turn, "step": step, "thread": self.thread, "status": "denied", "model": self.model, "at": datetime.now(timezone.utc).isoformat()})
                raise
        self.calls = step
        safe_messages, audit = sanitize_messages(messages, tools)
        url = self.base_url + "/chat/completions"
        payload = {
            "model": self.model,
            "messages": safe_messages,
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": t["function"]["name"],
                        "description": t["function"]["description"],
                        "parameters": t["function"]["parameters"],
                    },
                }
                for t in tools
            ],
            "tool_choice": "required",
            "parallel_tool_calls": False,
            "max_tokens": 400,
        }
        started = time.perf_counter()
        row = {
            "turn": self.turn,
            "step": step,
            "reservation": ordinal,
            "thread": self.thread,
            "model": self.model,
            "at": datetime.now(timezone.utc).isoformat(),
            "payload_audit": audit,
        }
        result = None
        status_code = None
        try:
            transmit(url, "live")
            with httpx.Client(timeout=45.0, transport=httpx.HTTPTransport(retries=0)) as client:
                response = client.post(url, json=payload, headers={"Authorization": f"Bearer {self.api_key}"})
            status_code = response.status_code
            row["http_status"] = status_code
            if status_code >= 400:
                raise RuntimeError("PROVIDER_HTTP")
            try:
                result = response.json()
            except Exception as exc:
                row["error_type"] = "JSON_DECODE"
                raise RuntimeError("PROVIDER_DECODE") from exc
        except Exception as exc:
            row["status"] = "error"
            row["error_type"] = row.get("error_type") or type(exc).__name__
            if "timeout" in type(exc).__name__.lower() or "timeout" in str(exc).lower():
                row["error_type"] = "TIMEOUT"
            row["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
            self._record(row)
            raise
        choice = ((result.get("choices") or [{}])[0]) if isinstance(result, dict) else {}
        message = choice.get("message") if isinstance(choice, dict) else {}
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        tool = None
        arguments = None
        call_id = None
        if isinstance(calls, list) and calls and isinstance(calls[0], dict):
            fn = calls[0].get("function") or {}
            tool = fn.get("name")
            arguments = fn.get("arguments")
            call_id = calls[0].get("id")
        usage = result.get("usage") if isinstance(result, dict) else None
        row.update(
            {
                "status": "ok",
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                "finish_reason": choice.get("finish_reason") if isinstance(choice, dict) else None,
                "call_id": call_id,
                "tool": tool,
                "arguments": arguments,
                "usage": usage if isinstance(usage, dict) else None,
                "tool_call_count": len(calls) if isinstance(calls, list) else 0,
            }
        )
        self._record(row)
        self.last_usage = usage
        return result
