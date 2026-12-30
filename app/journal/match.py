"""按用户点名的词项定位唯一来源。先整词命中，再允许两字缩写按顺序落在原话里。"""
from __future__ import annotations

import re

DEFAULT_STOP = {
    "刚才", "那条", "这条", "奇遇", "手账", "旅行", "记录", "这本", "今天", "一条", "那次",
    "旅行记录", "只留", "还是", "想把", "用进", "不要", "别再", "拿掉", "去掉",
    "移出", "撤回", "使用", "写进", "放进", "那份", "这份", "小记", "退出", "这次",
    "那把", "一把", "以前", "之前", "加入", "完成", "任务", "新发现", "当时", "原话",
    "怎么", "说的", "什么", "这扇", "那扇", "最后", "一段", "一页", "有一", "一个",
    "没有", "可以", "这个", "那个", "我当", "怎么说",
}


def ngrams(text: str, stop: set[str] | None = None) -> list[str]:
    blocked = DEFAULT_STOP if stop is None else stop
    tokens: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fff]+", text or ""):
        for size in (4, 3, 2):
            for index in range(0, max(0, len(run) - size + 1)):
                piece = run[index : index + size]
                if piece not in blocked and piece not in tokens:
                    tokens.append(piece)
    return tokens


def _in_order(token: str, blob: str) -> bool:
    cursor = iter(blob)
    return all(char in cursor for char in token)


def score_blob(tokens: list[str], blob: str) -> int:
    text = str(blob or "")
    exact = sum(len(token) for token in tokens if token in text)
    if exact:
        return exact
    return sum(len(token) for token in tokens if len(token) == 2 and _in_order(token, text))


def unique_best(scored: list[tuple[int, object]]) -> object | None:
    ranked = [(score, item) for score, item in scored if score > 0]
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    if not ranked:
        return None
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        return None
    return ranked[0][1]
