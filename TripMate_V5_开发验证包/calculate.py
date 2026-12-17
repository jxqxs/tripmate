"""用 JSON 运行 TripMate 两项规则。固定本机服务，拒绝自定义命令和外部地址。"""
import argparse
import asyncio
import configparser
import json
import sys
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from rules import (
    BudgetRequest, BudgetResult, WindowRequest, WindowResult,
    check_visit_window, summarize_trip_cost,
)

HERE = Path(__file__).resolve().parent
OPERATIONS = {
    "window": (WindowRequest, WindowResult, check_visit_window),
    "budget": (BudgetRequest, BudgetResult, summarize_trip_cost),
}


async def query_server(cfg, func, request, result_type):
    """只运行安装目录下的固定服务，不使用命令行传递业务数据。"""
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(HERE/"travel_mcp.py")],
        env={"PYTHONUTF8":"1", "PYTHONUNBUFFERED":"1"},
    )
    startup = timedelta(seconds=cfg.getint("mcp.rules", "startup_timeout_s"))
    call_limit = timedelta(milliseconds=cfg.getint("mcp.rules", "timeout_ms"))
    allowed = set(cfg["mcp.rules"]["allowlist"].split(","))
    if allowed != {op[2].__name__ for op in OPERATIONS.values()}:
        raise RuntimeError("unexpected_allowlist")
    async with stdio_client(params) as (rd, wr):
        async with ClientSession(rd, wr, read_timeout_seconds=startup) as session:
            hello = await session.initialize()
            if (hello.protocolVersion != cfg["mcp"]["protocol_revision"]
                    or hello.serverInfo.name != "tripmate-rules"):
                raise RuntimeError("handshake")
            inventory = await session.list_tools()
            if (inventory.nextCursor or len(inventory.tools) != len(allowed)
                    or {tool.name for tool in inventory.tools} != allowed):
                raise RuntimeError("unexpected_tools")
            res = await session.call_tool(
                func.__name__, {"request":request.model_dump(mode="json")},
                read_timeout_seconds=call_limit,
            )
            if res.isError or res.structuredContent is None:
                raise RuntimeError("tool")
            return result_type.model_validate(res.structuredContent)


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=list(OPERATIONS))
    parser.add_argument("input", type=Path)
    parser.add_argument("--transport", choices=["direct", "stdio"])
    opts = parser.parse_args()
    cfg = configparser.ConfigParser(interpolation=None, strict=True)
    with (HERE/"config.ini").open(encoding="utf-8-sig") as f:
        cfg.read_file(f)
    transport = opts.transport or cfg["mcp.rules"]["transport"]
    if opts.input.stat().st_size > 64 * 1024:
        raise ValueError("input_size")
    req_type, result_type, func = OPERATIONS[opts.operation]
    req = req_type.model_validate(json.loads(opts.input.read_text(encoding="utf-8-sig")))
    if transport == "direct":
        result = func(req)
    elif transport == "stdio":
        # 为了确认测试确实经过 MCP，命令行不静默回退到直接调用。
        result = asyncio.run(query_server(cfg, func, req, result_type))
    else:
        raise ValueError("unsupported_transport")
    print(result.model_dump_json())


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        # 错误消息不回显输入文件的内容。
        sys.exit("CALC_FAIL " + type(exc).__name__)
