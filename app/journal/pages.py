"""手账页面管理：解析并执行删除某一页等确定性操作。

作用：对话里说“删除最后一页手账”“删掉第 2 页”时，真实修改最近一本手账的书稿，
不再只靠模型口头回复。
"""
from __future__ import annotations

import re
import uuid

from app.journal.book import latest_book_id, read_journal
from app.services.trips import TripError

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_DELETE_RE = re.compile(r"(删除|删掉|删去|去掉|移除|拿掉|清理|清掉)")
_PAGE_RE = re.compile(r"(页|page)", re.I)
_LAST_RE = re.compile(r"(最后一页|最后页|末页|尾页|最新一页|最后一页手账)")
_FIRST_RE = re.compile(r"(第一页|首页|开头一页)")
_ORDINAL_RE = re.compile(r"第\s*([一二两三四五六七八九十\d]{1,3})\s*页")
_PAGE_ID_RE = re.compile(r"(page_\d+)", re.I)
_QUESTION_RE = re.compile(r"(吗|怎么|如何|为什么|能不能|可不可以|要不要|是否|哪一页)")
_NEGATIVE_RE = re.compile(r"(先不|不要|别删|不用删|不删|取消|先别|留着|保留)")


def _cn_number(token: str) -> int | None:
    """作用：把中文或阿拉伯页码转成整数。
    输入：页码字符串。
    输出：整数；无法识别时为空。
    """
    text = str(token or "").strip()
    if text.isdigit():
        return int(text)
    if not text:
        return None
    if text == "十":
        return 10
    if "十" in text:
        left, right = text.split("十", 1)
        return (_CN_DIGITS.get(left, 1) if left else 1) * 10 + (_CN_DIGITS.get(right, 0) if right else 0)
    return _CN_DIGITS.get(text)


def parse_page_index(text: str, page_count: int) -> int | None:
    """作用：从自然语言里解析目标页序号。
    输入：用户原话、总页数。
    输出：从 0 开始的页序号；无法确定时为空。
    """
    value = str(text or "")
    if page_count <= 0:
        return None
    if _LAST_RE.search(value):
        return page_count - 1
    if _FIRST_RE.search(value):
        return 0
    match = _PAGE_ID_RE.search(value)
    if match:
        number = int(match.group(1).split("_", 1)[1])
        if 1 <= number <= page_count:
            return number - 1
    match = _ORDINAL_RE.search(value)
    if match:
        number = _cn_number(match.group(1))
        if number is not None and 1 <= number <= page_count:
            return number - 1
    return None


def is_delete_page_request(text: str) -> bool:
    """作用：判断用户是不是在要求删除手账的某一页。
    输入：用户原话。
    输出：是明确的删页指令则为真。
    """
    value = str(text or "").strip()
    if not value or len(value) > 80:
        return False
    if _NEGATIVE_RE.search(value) or _QUESTION_RE.search(value):
        return False
    if not _DELETE_RE.search(value) or not _PAGE_RE.search(value):
        return False
    # 只处理手账页面，避免把“删除行程里的页”之类误判。
    if not re.search(r"(手账|这本|书稿|这一页|最后一页|第\s*[一二两三四五六七八九十\d]{1,3}\s*页)", value):
        return False
    # 同一句里夹带记账、加入、修改等其他动作时交给模型逐个调用工具，避免快捷路径漏做。
    if re.search(r"(记账|花了|花费|消费|付了|加入|加进|写进|改成|修改|标题|添加|记录)", value):
        return False
    return bool(_LAST_RE.search(value) or _ORDINAL_RE.search(value) or _FIRST_RE.search(value) or re.search(r"(这页|这一页|当前页|本页)", value))


def has_deletable_page(runtime, owner_id, trip_id, spoken: str) -> bool:
    """作用：快捷删页前确认手账存在且目标页可删除。
    输入：runtime、归属、行程、原话。
    输出：可删除则为真。
    """
    try:
        journal_id = latest_book_id(runtime, owner_id, trip_id)
        if journal_id is None:
            return False
        current = read_journal(runtime, owner_id, journal_id)
        pages = (current.get("book") or {}).get("pages") or []
        if len(pages) <= 1:
            return False
        return parse_page_index(spoken, len(pages)) is not None
    except Exception:
        return False


def delete_journal_page(runtime, owner_id, trip_id, *, spoken: str = "", page_id: str = "") -> dict:
    """作用：从最近一本手账里删除指定页或最后一页，并写入新版本。
    输入：runtime、归属、行程、用户原话、可选页面 ID。
    输出：{journal, removed_page_id, removed_title, page_count}。
    """
    journal_id = latest_book_id(runtime, owner_id, trip_id)
    if journal_id is None:
        raise TripError(404, "NO_JOURNAL")
    current = read_journal(runtime, owner_id, journal_id)
    book = current.get("book") if isinstance(current.get("book"), dict) else {}
    pages = [page for page in (book.get("pages") or []) if isinstance(page, dict)]
    if not pages:
        raise TripError(409, "NO_PAGE")
    if len(pages) <= 1:
        raise TripError(409, "LAST_PAGE")
    index: int | None = None
    if page_id:
        index = next((pos for pos, page in enumerate(pages) if str(page.get("page_id") or "") == str(page_id)), None)
    if index is None:
        index = parse_page_index(spoken, len(pages))
    if index is None:
        index = len(pages) - 1  # 未指明页码时默认最后页
    if index < 0 or index >= len(pages):
        raise TripError(422, "PAGE_MISSING")
    removed = pages[index]
    kept = pages[:index] + pages[index + 1 :]
    from app.journal.service import _commit_version, _load_current, _payload

    journal_row, version = _load_current(runtime, owner_id, journal_id)
    payload = _payload(version)
    next_book = dict(payload.get("book") or book)
    next_book["pages"] = kept
    next_book["page_count"] = len(kept)
    payload["book"] = next_book
    from app.journal.service import refresh_current_fields

    refresh_current_fields(payload)
    new_revision = int(journal_row["current_revision"]) + 1
    _commit_version(runtime, owner_id, journal_id, new_revision, payload)
    saved = read_journal(runtime, owner_id, journal_id)
    return {
        "journal": saved,
        "removed_page_id": str(removed.get("page_id") or ""),
        "removed_title": str(removed.get("title") or ((removed.get("compose") or {}).get("pageTitle") or "")),
        "page_count": len(kept),
    }
