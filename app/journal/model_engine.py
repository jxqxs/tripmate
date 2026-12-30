"""真实文本模型意图识别。只发送业务状态和用户原句，不发送题号或答案。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from dotenv import load_dotenv

from app.ai.transport import LiveTransport, ModelCall
from app.core.settings import ROOT
from app.journal.decode import InvalidIntent, decode_evidence, decode_native
from app.journal.intent_native import NativeIntent

PROMPT_PATH = Path(__file__).with_name("intent_prompt.txt")
PROMPT_VERSION = "r4.1-intent-v1"
LAST_DECODE: dict = {}
MODEL_NAME = "qwen-plus"
TEMPERATURE = 0
MAX_TOKENS = 800
TIMEOUT_NOTE = "plan"


def load_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _credentials() -> tuple[str, str]:
    load_dotenv(ROOT / "document" / ".env", override=False)
    base = (os.environ.get("DASHSCOPE_BASE_URL") or "").strip()
    key = (os.environ.get("DASHSCOPE_API_KEY") or "").strip()
    if not base or not key:
        raise RuntimeError("missing_model_credentials")
    return base, key


def _extract_json(text: str):
    """作用：严格解析完整正文。保留给旧调用点，内部走 decode_native。
    输入：模型正文。
    输出：原生意图列表。
    """
    return decode_native(text)


async def recognize_model(state: dict, utterance: str) -> tuple[list[NativeIntent], dict]:
    """作用：把同一份状态和原句交给已批准文本模型，取回结构化意图。
    输入：state、utterance。不含题号、标签或标准答案。
    输出：意图列表，以及脱敏用量。失败时抛出异常，由观察层回退规则。
    """
    base, key = _credentials()
    transport = LiveTransport(base, key)
    user = json.dumps({"state": state, "utterance": utterance}, ensure_ascii=False)
    call = ModelCall(
        TIMEOUT_NOTE,
        MODEL_NAME,
        [user],
        [],
        False,
        system=load_prompt(),
        max_tokens=MAX_TOKENS,
        temperature=TEMPERATURE,
    )
    outcome = await transport.send(call)
    usage = {
        "provider_calls": 1,
        "input_tokens": outcome.input_tokens,
        "output_tokens": outcome.output_tokens,
        "status": outcome.kind,
        "model": MODEL_NAME,
        "prompt_version": PROMPT_VERSION,
        "choice_count": getattr(outcome, "choice_count", None),
        "concat_method": "single_message_content",
        "chunk_order": [0],
        "attempts": 1,
    }
    if outcome.kind != "ok":
        raise RuntimeError(outcome.kind)
    text = str((outcome.body or {}).get("text") or "")
    try:
        intents = decode_native(text)
    except InvalidIntent as exc:
        LAST_DECODE.clear()
        LAST_DECODE.update(decode_evidence(text, exc))
        LAST_DECODE["choice_count"] = getattr(outcome, "choice_count", None)
        usage["decode"] = dict(LAST_DECODE)
        raise
    LAST_DECODE.clear()
    return intents, usage
