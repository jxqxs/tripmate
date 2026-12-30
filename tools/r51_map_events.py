"""把采集到的运行时事件映射成 verify_events 所需的七步单来源视图。不补写未发生的事件。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

EXPECTED = {
    "F03": ["grant", "read", "build"],
    "F04": ["revoke"],
    "F06": ["recall"],
    "G03": ["record", "read", "build"],
    "J02": ["abort"],
    "J04": ["grant", "read", "build"],
    "J05": ["replay"],
}


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _pick(rows: list[dict], name: str, source: str) -> dict | None:
    matched = [
        row
        for row in rows
        if row.get("event") == name
        and (not source or str(row.get("source") or "") == source or str(row.get("moment") or "") == source)
    ]
    if matched:
        return matched[0]
    typed = [row for row in rows if row.get("event") == name]
    return typed[0] if len(typed) == 1 else None


def map_batch(root: Path, traces: Path | None = None) -> list[dict]:
    first = _rows(root / "first.jsonl")
    if not first:
        return []
    run = first[0].get("run") or ""
    traces = traces or (root / "runtime-traces.jsonl")
    by_attempt = {row.get("attempt_ref"): row for row in _rows(traces)}
    envelopes = []
    build_ref = ""
    for row in first[1:]:
        name = f"{row.get('group', '')}{str(row.get('turn', '')).zfill(2)}"
        if name not in EXPECTED:
            continue
        attempt = ((row.get("result") or {}).get("attempt_ref") or "")
        trace = by_attempt.get(attempt) or {}
        runtime = list(trace.get("events") or [])
        state = ((row.get("after") or {}).get("state") or {})
        source = str(state.get("old_source" if name == "F04" else "source") or "")
        events = []
        for event_name in EXPECTED[name]:
            hit = _pick(runtime, event_name, source)
            if hit is None and event_name in {"read", "build"}:
                moment = next((item.get("moment") for item in events if item.get("moment")), "")
                hit = _pick(runtime, event_name, moment) if moment else None
            if hit is None:
                events = []
                break
            item = {
                "event": event_name,
                "ref": f"{name}-{hit.get('seq')}",
                "seq": int(hit.get("seq") or 0),
                "source": source,
                "version": str(hit.get("version") or ""),
                "commit_ref": str(hit.get("commit_ref") or ""),
                "snapshot_ref": str(hit.get("snapshot_ref") or ""),
                "moment": str(hit.get("moment") or ""),
                "book": str(hit.get("book") or ""),
                "revision": hit.get("revision"),
                "page": str(hit.get("page") or ""),
                "section": str(hit.get("section") or ""),
                "original_build_ref": str(hit.get("original_build_ref") or ""),
            }
            events.append(item)
        if name in {"F03", "G03", "J04"} and len(events) == 3:
            version = events[1].get("version") or events[0].get("version") or events[2].get("version")
            for item in events:
                if version:
                    item["version"] = str(version)
            events[1]["write_ref"] = events[0]["ref"]
            events[2]["read_ref"] = events[1]["ref"]
            if name == "J04":
                build_ref = events[2]["ref"]
        if name == "J05" and events:
            events[0]["original_build_ref"] = build_ref or events[0].get("original_build_ref") or ""
        envelopes.append(
            {
                "run": run,
                "case_ref": (row.get("meta") or {}).get("case_ref") or "",
                "attempt_ref": attempt,
                "request_key": row.get("request_key") or "",
                "capture": "runtime",
                "events": events,
            }
        )
    return envelopes


def main() -> int:
    if len(sys.argv) < 2:
        print("python -B tools/r51_map_events.py BATCH_DIRECTORY [OUT.jsonl]", file=sys.stderr)
        return 2
    root = Path(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else root / "events.jsonl"
    envelopes = map_batch(root)
    out.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in envelopes), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
