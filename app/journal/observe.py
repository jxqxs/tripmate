"""只读观察：装载隔离状态，识别意图，禁止确认、写入、发奖和外部业务工具。"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import time
import uuid

from app.core import net
from app.journal.capture import is_control_speech, local_capture
from app.journal.decode import InvalidIntent
from app.journal.intent_native import NativeIntent
from app.journal.model_engine import LAST_DECODE, recognize_model
from app.journal.resolve import resolve_intents, to_aliases
from app.journal.rule_engine import recognize_rule
from app.journal.validate import carried_fact, speech_profile, validate_candidates

TRACE_LOG: list[dict] = []


def fingerprint(state: dict) -> str:
    return hashlib.sha256(json.dumps(state, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _fresh_state(state: dict) -> dict:
    loaded = copy.deepcopy(state or {})
    for key in ("city", "local_time", "timezone", "schedule", "journal", "active_quest", "records", "pending", "focus", "context", "trip_capture"):
        loaded.setdefault(key, None if key in {"journal", "active_quest", "focus"} else ([] if key in {"schedule", "records", "pending", "context"} else loaded.get(key)))
    return loaded


def _stage_aliases(intents: list[NativeIntent]) -> list[str]:
    try:
        return to_aliases(intents)
    except Exception:
        return [item.kind for item in intents]


def _observe(state: dict, utterance: str, engine: str) -> dict:
    started = time.perf_counter()
    trace_ref = uuid.uuid4().hex
    loaded = _fresh_state(state)
    state_loaded = fingerprint(loaded) == fingerprint(_fresh_state(state))
    writes = 0
    provider_calls = 0
    fallback = False
    source = engine
    usage = {}
    failure_stage = ""
    exception_type = ""
    fallback_reason = ""
    provider_status = ""
    decode_info = {}
    external_before = net.external_requests
    native = []
    resolved = []
    memory = []
    executable = []
    evidence = []
    try:
        if engine == "rule":
            native = recognize_rule(loaded, utterance)
            source = "rule"
        else:
            try:
                native, usage = asyncio.run(recognize_model(loaded, utterance))
                provider_calls = int(usage.get("provider_calls") or 1)
                provider_status = str(usage.get("status") or "")
                source = "model"
            except Exception as exc:
                native = recognize_rule(loaded, utterance)
                fallback = True
                source = "rule"
                failure_stage = getattr(exc, "stage", "") or "model"
                cause = exc.__cause__
                exception_type = type(cause).__name__ if cause is not None else type(exc).__name__
                fallback_reason = getattr(exc, "reason", "") or str(exc)[:80]
                provider_status = fallback_reason
                decode_info = dict(usage.get("decode") or LAST_DECODE or {})
                if isinstance(exc, InvalidIntent):
                    decode_info = decode_info or {"reason": exc.reason, "failure_stage": exc.stage}
                provider_calls = max(provider_calls, net.external_requests - external_before, 1 if net.external_requests > external_before else 0)
                if provider_calls < 1:
                    provider_calls = 1 if usage else 0
        resolved = resolve_intents(loaded, native, utterance)
        memory = list(resolved)
        quotes = [item for item in local_capture(utterance) if item and not is_control_speech(item)]
        profile = speech_profile(utterance)
        if (
            native
            and quotes
            and not carried_fact(utterance)
            and not profile.get("consult")
            and not profile.get("quote")
            and not any(item.kind == "record" for item in memory)
            and not any(item.kind in {"plan", "edit", "finish", "include", "revoke", "correct", "generate"} for item in memory)
        ):
            memory.append(NativeIntent(kind="record", object="memory", params={"kind": "experience", "count": 1}))
        origin = "rule" if source == "rule" or fallback else "model"
        if not native:
            executable, evidence = [], [{"reason": "unrecognized", "kept": False}]
        else:
            executable, evidence = validate_candidates(loaded, utterance, resolved, origin=origin, allow_chat_fill=True)
        actions = to_aliases(executable)
        if not actions and native and all(item.kind == "chat" for item in native):
            actions = ["chat"]
        if not native:
            failure_stage = failure_stage or "recognize"
        elif native and not resolved:
            failure_stage = failure_stage or "resolve"
        elif resolved and not executable:
            failure_stage = failure_stage or "validate"
    except Exception as exc:
        actions = []
        failure_stage = failure_stage or "observe"
        exception_type = type(exc).__name__
        if engine == "model" and not fallback:
            fallback = True
            source = "error"
            fallback_reason = exception_type
    elapsed_ms = round(1000 * (time.perf_counter() - started), 2)
    outbound = max(0, net.external_requests - external_before)
    if engine == "rule":
        provider_calls = 0
    elif provider_calls < 1:
        provider_calls = outbound
    row = {
        "actions": actions,
        "source": source,
        "fallback": bool(fallback),
        "trace_ref": trace_ref,
        "provider_calls": int(provider_calls),
        "business_writes": writes,
        "state_loaded": bool(state_loaded),
        "ms": elapsed_ms,
        "outbound": outbound,
        "usage": {key: usage.get(key) for key in ("input_tokens", "output_tokens", "model", "prompt_version", "status", "choice_count", "concat_method", "attempts") if key in usage},
        "engine": engine,
        "failure_stage": failure_stage,
        "exception_type": exception_type,
        "timeout_ms": 45000 if engine == "model" else None,
        "provider_status": provider_status or (usage.get("status") if usage else None),
        "request_ref": trace_ref,
        "token_usage": {
            "input_tokens": usage.get("input_tokens") if usage else None,
            "output_tokens": usage.get("output_tokens") if usage else None,
        },
        "fallback_reason": fallback_reason or None,
        "price_card_version": None,
        "decode": decode_info or None,
        "stages": {
            "native": _stage_aliases(native),
            "resolved": _stage_aliases(resolved),
            "memory": _stage_aliases(memory),
            "executable": actions,
        },
        "suppressions": [item for item in evidence if not item.get("kept")],
    }
    TRACE_LOG.append(
        {
            "trace_ref": trace_ref,
            "engine": engine,
            "source": source,
            "fallback": fallback,
            "provider_calls": provider_calls,
            "business_writes": writes,
            "ms": elapsed_ms,
            "actions": actions,
            "failure_stage": failure_stage,
            "exception_type": exception_type,
            "fallback_reason": fallback_reason or None,
        }
    )
    return row


def route_rule(state: dict, utterance: str) -> dict:
    return _observe(state, utterance, "rule")


def route_model(state: dict, utterance: str) -> dict:
    return _observe(state, utterance, "model")
