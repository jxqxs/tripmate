"""隔离测试用的运行时事件。只在 TM_QA_EVENTS=1 时落盘，不含口令。"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

LOG = Path(os.environ.get("TM_QA_EVENT_LOG", "/tmp/tm-r51-events.ndjson"))
_LOCK = threading.Lock()
_SEQ = 0
_SEQ_READY = False


def _sync_seq() -> None:
    """进程重启后接着日志里的最大序号，避免旧行把新事件挡在 since 之外。"""
    global _SEQ, _SEQ_READY
    if _SEQ_READY:
        return
    highest = 0
    if LOG.exists():
        for line in LOG.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                highest = max(highest, int(json.loads(line).get("seq") or 0))
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
    _SEQ = max(_SEQ, highest)
    _SEQ_READY = True


def enabled() -> bool:
    return str(os.environ.get("TM_QA_EVENTS") or "") == "1"


def reset() -> None:
    global _SEQ, _SEQ_READY
    with _LOCK:
        _SEQ = 0
        _SEQ_READY = True
        if LOG.exists():
            LOG.unlink()


def emit(event: str, **fields) -> dict | None:
    if not enabled():
        return None
    global _SEQ
    with _LOCK:
        _sync_seq()
        _SEQ += 1
        row = {
            "seq": _SEQ,
            "event": event,
            "at": datetime.now(timezone.utc).isoformat(),
        }
        for key, value in fields.items():
            if value is None:
                continue
            row[key] = value
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row


def read_since(seq: int = 0) -> list[dict]:
    with _LOCK:
        _sync_seq()
    if not LOG.exists():
        return []
    rows = []
    for line in LOG.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if int(row.get("seq") or 0) > seq:
            rows.append(row)
    return rows


def last_seq() -> int:
    rows = read_since(0)
    return max((int(row.get("seq") or 0) for row in rows), default=0)
