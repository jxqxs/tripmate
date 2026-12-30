"""R4.2 注入校验适配器。只翻译标签并调用共享校验，不重跑识别器。"""
from __future__ import annotations

import copy

from app.core import net
from app.journal.validate import labels_from_native, native_from_labels, validate_candidates


def check_candidates(state, utterance, candidates):
    loaded = copy.deepcopy(state or {})
    before = net.external_requests
    native = native_from_labels(list(candidates or []))
    kept, _evidence = validate_candidates(loaded, utterance or "", native, origin="injected", allow_chat_fill=True)
    labels = labels_from_native(kept)
    return {
        "actions": labels,
        "provider_calls": 0,
        "business_writes": 0,
        "outbound": max(0, net.external_requests - before),
    }
