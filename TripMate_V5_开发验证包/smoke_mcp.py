"""启动本地 MCP 子进程，做真实协议通信。只发送合成数据，不读取供应商凭证。"""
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
WINDOW = "check_visit_window"
COST = "summarize_trip_cost"
CONTRACT = {
    WINDOW: (WindowRequest, WindowResult, check_visit_window),
    COST: (BudgetRequest, BudgetResult, summarize_trip_cost),
}


def check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def demo_cases():
    w = dict(remaining_s=2400, travel_s=1200, activity_s=600, buffer_s=900)
    items = [
        dict(slot=1, unit_fen=18000, quantity=2),
        dict(slot=2, unit_fen=32000, quantity=1),
        dict(slot=3, unit_fen=26000, quantity=1),
        dict(slot=4, unit_fen=4000, quantity=2),
    ]
    def budget(lines):
        return dict(budget_fen=120000, items=lines)

    return [
        ("window_short", WINDOW, w, {"status":"conflict", "available_s":300, "slack_s":-300}),
        ("window_equal", WINDOW, dict(w,activity_s=300), {"status":"fits", "slack_s":0}),
        ("window_ok", WINDOW, dict(w,activity_s=60), {"status":"fits", "slack_s":240}),
        ("route_unknown", WINDOW, dict(w,travel_s=None), {"status":"unknown", "available_s":None}),
        ("time_negative", WINDOW, dict(w,travel_s=-1), None),
        ("extra_field", WINDOW, dict(w,user_name="demo"), None),
        ("budget_original", COST, budget(items), {"status":"within", "known_fen":102000}),
        ("budget_removed", COST, budget(items[:3]), {"known_fen":94000, "remaining_fen":26000}),
        ("budget_unknown", COST, budget([items[0],dict(items[1],unit_fen=None),items[2]]),
         {"status":"unknown", "known_fen":62000, "unknown_slots":[2], "remaining_fen":None}),
        ("actual_replaces", COST, budget([dict(items[0],actual_total_fen=33000)]),
         {"status":"within", "known_fen":33000}),
        ("actual_zero", COST, budget([dict(items[1],actual_total_fen=0)]), {"known_fen":0}),
        ("known_exceeds", COST, budget([dict(items[0],unit_fen=70000),dict(items[1],unit_fen=None)]),
         {"status":"exceeded", "known_fen":140000, "remaining_fen":None}),
        ("duplicate_slot", COST, budget([items[0],items[0]]), None),
        ("float_fen", COST, budget([dict(items[1],unit_fen=1.2)]), None),
    ]


async def main():
    cfg = configparser.ConfigParser(interpolation=None, strict=True)
    with (HERE/"config.ini").open(encoding="utf-8-sig") as f:
        cfg.read_file(f)
    # 本命令只测固定的本地实现，故意忽略应用阶段、远端连接与切换开关。
    allowed = set(cfg["mcp.rules"]["allowlist"].split(","))
    check(allowed == set(CONTRACT), "unexpected allowlist")
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(HERE/"travel_mcp.py")],
        env={"PYTHONUTF8":"1", "PYTHONUNBUFFERED":"1"},
    )
    cases = demo_cases()
    # 最后用一个合法请求确认错误未污染连接。
    cases.append(cases.pop(7))
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=15)) as client:
            hello = await client.initialize()
            check(hello.protocolVersion == cfg["mcp"]["protocol_revision"], "protocol")
            check(hello.serverInfo.name == "tripmate-rules", "server")
            listed = await client.list_tools()
            check(listed.nextCursor is None and len(listed.tools)==2, "inventory")
            check({t.name for t in listed.tools} == allowed, "unexpected tool")
            for t in listed.tools:
                check(t.inputSchema and t.outputSchema and t.annotations.readOnlyHint, "schema")
            print("CONNECTED", hello.protocolVersion, sorted(allowed))
            for ident, name, payload, expected in cases:
                check(name in allowed, "denied")
                # 故意把四类坏参数送给自己的测试进程，验证服务端也会拒绝。
                result = await client.call_tool(name, {"request":payload})
                if expected is None:
                    check(result.isError, ident)
                else:
                    check(not result.isError and result.structuredContent is not None, ident)
                    req_cls, out_cls, direct = CONTRACT[name]
                    parsed = out_cls.model_validate(result.structuredContent)
                    check(parsed == direct(req_cls.model_validate(payload)), ident + "_parity")
                    check(all(getattr(parsed,k)==v for k,v in expected.items()), ident)
                print("PASS",ident)
    print(json.dumps({"status":"PASS","tools":len(allowed),"cases":len(cases),"external_calls":0}))


if __name__ == "__main__":
    asyncio.run(main())
