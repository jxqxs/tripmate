"""TripMate 只读计算工具。通过 stdio 运行，无网络和数据库依赖。"""
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from mcp.server.fastmcp.server import Settings

from rules import check_visit_window, summarize_trip_cost


def build_server() -> FastMCP:
    # 固定版本的 SDK 在 Settings 中前向引用 FastMCP，在两个类加载完毕后解析类型。
    Settings.model_rebuild()
    server = FastMCP("tripmate-rules", log_level="ERROR")
    hints = ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
    )
    for tool in (check_visit_window, summarize_trip_cost):
        server.tool(annotations=hints, structured_output=True)(tool)
    return server


if __name__ == "__main__":
    # 标准输出只走协议消息，勿在这里 print 调试数据。
    build_server().run(transport="stdio")
