"""采集源头脱敏。不打印敏感值。"""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit

SENSITIVE_KEY = re.compile(
    r"^(?:password|passwd|passphrase|authorization|proxy-authorization|cookie|set-cookie|api[_-]?key|secret|(?:[a-z]+[_-])?token|csrf|x-csrf-token|headers)$",
    re.I,
)
LOGIN_PATHS = {"/api/v1/sessions", "/api/v1/sessions/refresh"}
KEEP_BODY_KEYS = {"text", "trip_id", "thread_id", "persona", "action", "title", "plan", "join_journal", "kind", "note"}


def digest(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def _strip(obj):
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if SENSITIVE_KEY.fullmatch(str(key)):
                if value not in (None, "", [], {}):
                    out[key] = "[redacted]"
                continue
            out[key] = _strip(value)
        return out
    if isinstance(obj, list):
        return [_strip(item) for item in obj]
    if isinstance(obj, str) and obj.lstrip().startswith(("{", "[", '"')):
        try:
            parsed = json.loads(obj)
        except ValueError:
            return obj
        return json.dumps(_strip(parsed), ensure_ascii=False)
    return obj


def redact_capture(raw):
    if isinstance(raw, list):
        return [redact_capture(item) for item in raw]
    if not isinstance(raw, dict):
        return raw
    item = dict(raw)
    url = str(item.get("url") or "")
    path = urlsplit(url).path.rstrip("/") or url
    headers = item.pop("headers", None) or {}
    key = str(item.get("idempotency_key") or headers.get("idempotency-key") or headers.get("Idempotency-Key") or "")
    if key:
        item["idempotency_digest"] = digest(key)
    item.pop("idempotency_key", None)
    if path in LOGIN_PATHS or path.endswith("/sessions"):
        item.pop("body", None)
        item["body_removed"] = True
        item["route"] = "/api/v1/sessions"
        return _strip(item)
    body = item.get("body")
    if isinstance(body, str) and body:
        if "password=" in body or "username=" in body:
            parsed = parse_qs(body, keep_blank_values=True)
            item["body"] = {name: ["[redacted]"] for name in parsed}
            item["body_removed"] = True
        else:
            try:
                parsed = json.loads(body)
            except ValueError:
                item["body"] = "[unparsed]"
            else:
                if isinstance(parsed, dict):
                    kept = {name: parsed[name] for name in KEEP_BODY_KEYS if name in parsed}
                    item["body"] = json.dumps(_strip(kept or _strip(parsed)), ensure_ascii=False)
                else:
                    item["body"] = json.dumps(_strip(parsed), ensure_ascii=False)
    elif isinstance(body, dict):
        item["body"] = _strip(body)
    return _strip(item)


def sensitive_paths(obj, prefix="$"):
    found = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}.{key}"
            if SENSITIVE_KEY.fullmatch(str(key)) and value not in (None, "", [], {}, "[redacted]"):
                found.append(path)
            found.extend(sensitive_paths(value, path))
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            found.extend(sensitive_paths(value, f"{prefix}[{index}]"))
    elif isinstance(obj, str) and obj.lstrip().startswith(("{", "[")):
        try:
            found.extend(sensitive_paths(json.loads(obj), prefix))
        except ValueError:
            return found
    return found
