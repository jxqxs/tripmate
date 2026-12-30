"""第四轮原生意图结构。评分别名不放在这里。"""
from __future__ import annotations

from dataclasses import dataclass, field


KINDS = {
    "plan",
    "edit",
    "finish",
    "include",
    "revoke",
    "correct",
    "accept",
    "reject",
    "ask",
    "chat",
    "record",
    "recall",
    "generate",
}
ASK_SLOTS = {"stop", "time", "edit", "page", "source", "target"}
EDIT_OPS = {"shorten", "retro", "title", "text"}


@dataclass
class NativeIntent:
    kind: str
    object: str = ""
    target_hint: str = ""
    params: dict = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    negated: bool = False
    depends_on: list[int] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "object": self.object,
            "target_hint": self.target_hint,
            "params": dict(self.params),
            "missing": list(self.missing),
            "negated": bool(self.negated),
            "depends_on": list(self.depends_on),
        }


def parse_native_payload(payload) -> list[NativeIntent]:
    """作用：把模型 JSON 收成原生意图。形状不对就拒绝，交给调用方回退。
    输入：payload 为已解析对象。
    输出：意图列表。空列表表示未识别。
    """
    if not isinstance(payload, dict):
        raise ValueError("payload")
    rows = payload.get("intents")
    if rows is None and isinstance(payload.get("actions"), list):
        rows = payload.get("actions")
    if not isinstance(rows, list):
        raise ValueError("intents")
    intents: list[NativeIntent] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("intent")
        kind = str(row.get("kind") or "").strip()
        if kind not in KINDS:
            raise ValueError("kind")
        missing = [str(item) for item in (row.get("missing") or []) if str(item) in ASK_SLOTS]
        params = row.get("params") if isinstance(row.get("params"), dict) else {}
        depends = []
        for item in row.get("depends_on") or []:
            if isinstance(item, int):
                depends.append(item)
        intents.append(
            NativeIntent(
                kind=kind,
                object=str(row.get("object") or ""),
                target_hint=str(row.get("target_hint") or row.get("target") or ""),
                params=params,
                missing=missing,
                negated=bool(row.get("negated")),
                depends_on=depends,
            )
        )
    return intents
