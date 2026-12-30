"""严格解码模型意图正文。只接受一个根对象，不截取、不拼接、不执行半成品。"""
from __future__ import annotations

import json
import re

from app.journal.intent_native import NativeIntent, parse_native_payload


class InvalidIntent(ValueError):
    def __init__(self, reason: str, stage: str = "decode"):
        super().__init__(reason)
        self.reason = reason
        self.stage = stage


def _unique(values):
    out = {}
    for key, value in values:
        if key in out:
            raise InvalidIntent("duplicate_key")
        out[key] = value
    return out


def _constant(_):
    raise InvalidIntent("non_json_number")


def unwrap_body(text: str) -> str:
    """作用：只去掉整段围栏，不从混杂正文里截第一段 JSON。
    输入：模型正文。
    输出：待严格解析的正文。
    """
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?", "", raw).strip()
        raw = re.sub(r"```$", "", raw).strip()
    return raw


def decode_one(text: str, validate):
    """作用：严格解析完整正文。validate 失败必须抛异常。
    输入：完整正文、无副作用校验函数。
    输出：校验后的对象。
    """
    if not isinstance(text, str) or not text.strip():
        raise InvalidIntent("empty_content")
    try:
        envelope = json.loads(text, object_pairs_hook=_unique, parse_constant=_constant)
    except json.JSONDecodeError as exc:
        raise InvalidIntent("extra_data" if exc.msg == "Extra data" else "invalid_json") from exc
    except InvalidIntent:
        raise
    if not isinstance(envelope, dict):
        raise InvalidIntent("root_not_object")
    return validate(envelope)


def validate_native_schema(payload) -> list[NativeIntent]:
    """作用：按项目原生 schema 做无副作用校验。
    输入：已解析对象。
    输出：原生意图列表。
    """
    try:
        return parse_native_payload(payload)
    except ValueError as exc:
        raise InvalidIntent("schema", stage="schema") from exc


def decode_native(text: str) -> list[NativeIntent]:
    """作用：把模型正文收成原生意图。格式失败保留原异常链。
    输入：完整正文。
    输出：意图列表。
    """
    return decode_one(unwrap_body(text), validate_native_schema)


def decode_evidence(text: str, exc: BaseException | None = None) -> dict:
    """作用：记录解码失败的阶段和位置，不保存完整供应商响应。
    输入：正文、异常。
    输出：脱敏证据。
    """
    raw = text or ""
    cause = exc.__cause__ if exc is not None else None
    evidence = {
        "failure_stage": getattr(exc, "stage", "decode") if exc is not None else "",
        "exception_type": type(cause).__name__ if cause is not None else (type(exc).__name__ if exc is not None else ""),
        "reason": getattr(exc, "reason", "") if exc is not None else "",
        "body_chars": len(raw),
        "truncated": False,
        "concat_method": "single_message_content",
        "chunk_order": [0],
        "error_pos": getattr(cause, "pos", None) if isinstance(cause, json.JSONDecodeError) else None,
        "field_names": [],
    }
    stripped = unwrap_body(raw)
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            payload = json.loads(stripped)
            if isinstance(payload, dict):
                evidence["field_names"] = sorted(str(key) for key in payload.keys())
        except json.JSONDecodeError:
            evidence["field_names"] = []
    return evidence
