"""Isolated live QA quota ledger. No transport, credentials, or permission to call out.

Every actual model attempt must reserve a unique slot immediately before the network
request. Failed and timed-out attempts are never refunded. The ledger is process-shared
and survives restarts. Default: deny.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


class Denied(RuntimeError):
    pass


def _db_path(db: Path) -> Path:
    if not isinstance(db, Path) or not db.is_absolute():
        raise Denied("fixed absolute ledger path required")
    return db


def begin_turn(db: Path, *, thread: str, max_turns: int = 3) -> int:
    """Reserve a new server-side turn slot before any model call in this page request."""
    path = _db_path(db)
    if not isinstance(thread, str) or not thread:
        raise Denied("thread required")
    if type(max_turns) is not int or not 1 <= max_turns <= 3:
        raise Denied("outside QA scope")
    with closing(sqlite3.connect(path, isolation_level=None, timeout=5)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS turns (turn INTEGER PRIMARY KEY, thread TEXT NOT NULL, created_at TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS spent (turn INTEGER, step INTEGER, PRIMARY KEY(turn, step))")
            used = conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
            if used >= max_turns:
                raise Denied("batch turn limit")
            turn = used + 1
            conn.execute("INSERT INTO turns VALUES (?,?,?)", (turn, thread, datetime.now(timezone.utc).isoformat()))
            conn.commit()
            return int(turn)
        except Exception:
            conn.rollback()
            raise


def reserve(db: Path, *, turn: int, step: int, model: str, authorized=False, per_turn=6, total=18) -> int:
    """Reserve one attempt in the shared ledger, without refund on failure."""
    if authorized is not True or model != "qwen-plus":
        raise Denied("live QA disabled or model out of scope")
    if not all(type(n) is int for n in (turn, step, per_turn, total)):
        raise Denied("integer limits required")
    if not (1 <= turn <= 3 and 1 <= step <= per_turn <= 6 and 1 <= total <= 18):
        raise Denied("outside QA scope")
    path = _db_path(db)
    with closing(sqlite3.connect(path, isolation_level=None, timeout=5)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS turns (turn INTEGER PRIMARY KEY, thread TEXT NOT NULL, created_at TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS spent (turn INTEGER, step INTEGER, PRIMARY KEY(turn,step))")
            if conn.execute("SELECT 1 FROM turns WHERE turn = ?", (turn,)).fetchone() is None:
                raise Denied("unknown turn")
            used_total = conn.execute("SELECT COUNT(*) FROM spent").fetchone()[0]
            if used_total >= total:
                raise Denied("batch limit")
            used_turn = conn.execute("SELECT COUNT(*) FROM spent WHERE turn = ?", (turn,)).fetchone()[0]
            if used_turn >= per_turn:
                raise Denied("turn limit")
            try:
                conn.execute("INSERT INTO spent VALUES (?,?)", (turn, step))
            except sqlite3.IntegrityError as exc:
                raise Denied("duplicate slot") from exc
            conn.commit()
            return int(used_total) + 1
        except Exception:
            conn.rollback()
            raise


def quota(db: Path, *, turn: int | None = None, per_turn: int = 6, total: int = 18) -> dict:
    """Read-only ledger snapshot for run reports."""
    path = _db_path(db)
    with closing(sqlite3.connect(path, isolation_level=None, timeout=5)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS turns (turn INTEGER PRIMARY KEY, thread TEXT NOT NULL, created_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS spent (turn INTEGER, step INTEGER, PRIMARY KEY(turn, step))")
        rows = conn.execute("SELECT turn, step FROM spent ORDER BY turn, step").fetchall()
        turns = conn.execute("SELECT turn, thread FROM turns ORDER BY turn").fetchall()
    used_by_turn: dict[int, int] = {}
    for t, _ in rows:
        used_by_turn[int(t)] = used_by_turn.get(int(t), 0) + 1
    return {
        "total_used": len(rows),
        "total_limit": total,
        "turns": [{"turn": int(t), "thread": str(th)} for t, th in turns],
        "used_by_turn": {str(k): v for k, v in used_by_turn.items()},
        "per_turn_limit": per_turn,
        "slots": [[int(t), int(s)] for t, s in rows],
        "current_turn_used": used_by_turn.get(turn, 0) if turn is not None else None,
    }
