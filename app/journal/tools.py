"""V3 手账工具注册表。模型只发起请求，写入和权限留在应用内。"""
from pathlib import Path

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "journal_record",
            "description": "仅记录本轮用户提供的旅行事实或自述。quote 必须是本轮连续原文。",
        },
    },
    {
        "type": "function",
        "function": {
            "name": "journal_recall",
            "description": "在当前行程内读取素材。timeline、details、search、manage。",
        },
    },
    {
        "type": "function",
        "function": {
            "name": "journal_generate",
            "description": "用户明确要求做手账时创建草稿。正常使用 auto。",
        },
    },
]
CHAT_PROMPT = Path(__file__).with_name("chat.txt").read_text(encoding="utf-8")
VIEWS = {"timeline", "details", "search", "manage"}
MODES = {"auto", "brief", "full"}
ACTIONS = {"add", "correct", "omit"}


def allowed_tools(allow_capture: bool, may_generate: bool) -> list[str]:
    """作用：本轮可用工具。生成只在用户明确要求时打开。
    输入：是否允许记录、是否允许生成。
    输出：工具名列表。
    """
    names = ["journal_recall"]
    if allow_capture:
        names.append("journal_record")
    else:
        names.append("journal_record")  # 关闭记录后仍允许 omit
    if may_generate:
        names.append("journal_generate")
    return names


def validate_call(name: str, arguments: dict) -> dict:
    """作用：核对工具参数形状。用户、行程和权限不从模型参数读取。
    输入：name、arguments。
    输出：清洗后的参数。不合法时抛出 ValueError。
    """
    if not isinstance(arguments, dict):
        raise ValueError("arguments")
    if name == "journal_record":
        changes = arguments.get("changes")
        if not isinstance(changes, list) or not changes or len(changes) > 12:
            raise ValueError("changes")
        clean = []
        for item in changes:
            if not isinstance(item, dict):
                raise ValueError("change")
            action = str(item.get("action") or "")
            quote = str(item.get("quote") or "")
            if action not in ACTIONS or not quote or len(quote) > 180:
                raise ValueError("change")
            clean.append(
                {
                    "action": action,
                    "target": str(item.get("target") or "")[:32],
                    "expected_version": int(item.get("expected_version") or 0),
                    "node": str(item.get("node") or "")[:48],
                    "status": str(item.get("status") or "experienced"),
                    "kind": str(item.get("kind") or "detail"),
                    "quote": quote,
                }
            )
        extra = set(arguments) - {"changes"}
        if extra:
            raise ValueError("extra")
        return {"changes": clean}
    if name == "journal_recall":
        view = str(arguments.get("view") or "")
        ids = arguments.get("ids") if isinstance(arguments.get("ids"), list) else []
        query = str(arguments.get("query") or "")
        if view not in VIEWS or len(query) > 60:
            raise ValueError("recall")
        extra = set(arguments) - {"view", "ids", "query"}
        if extra:
            raise ValueError("extra")
        return {"view": view, "ids": [str(item) for item in ids], "query": query}
    if name == "journal_generate":
        mode = str(arguments.get("mode") or "")
        if mode not in MODES:
            raise ValueError("mode")
        extra = set(arguments) - {"mode"}
        if extra:
            raise ValueError("extra")
        return {"mode": mode}
    raise ValueError("unknown")


async def dispatch(runtime, owner_id, trip_id, name: str, arguments: dict, ctx: dict) -> dict:
    """作用：按注册表执行工具。行程和用户由宿主注入。
    输入：runtime、归属、行程、工具名、参数、上下文。
    输出：工具结果。生成成功时附带 book。
    """
    from app.journal.book import generate_book
    from app.journal.moments import apply_changes, recall_moments
    from app.services.trips import TripError

    args = validate_call(name, arguments)
    if name not in allowed_tools(bool(ctx.get("allow_capture", True)), bool(ctx.get("may_generate"))):
        raise PermissionError("该工具当前不可用")
    if name == "journal_record":
        if not ctx.get("allow_capture", True) and any(item["action"] != "omit" for item in args["changes"]):
            raise PermissionError("随行记录未开启或本轮禁止记录")
        return apply_changes(
            runtime,
            owner_id,
            trip_id,
            str(ctx.get("text") or ""),
            args["changes"],
            source_id=str(ctx.get("source_id") or ""),
            allow_capture=bool(ctx.get("allow_capture", True)),
            pin=bool(ctx.get("pin")),
        )
    if name == "journal_recall":
        return recall_moments(
            runtime,
            owner_id,
            trip_id,
            query=args["query"],
            view=args["view"],
            ids=args["ids"] or None,
        )
    if not ctx.get("may_generate"):
        raise PermissionError("本轮没有生成请求")
    try:
        journal = await generate_book(
            runtime,
            owner_id,
            trip_id,
            str(ctx.get("generate_key") or ctx.get("source_id") or "journal-generate"),
            {"text": "", "may_generate": True, "record_spoken": False, "mode": args["mode"]},
        )
    except TripError as exc:
        if exc.code == "EMPTY_MEMORY":
            return {"state": "empty", "hint": "还没有可以写下的经历。留一句你最想记住的话就好。"}
        raise
    book = journal.get("book") or {}
    return {
        "state": "ready",
        "page_count": int(book.get("page_count") or 0),
        "revision": journal.get("revision"),
        "journal_id": journal.get("journal_id"),
        "book": book,
    }
