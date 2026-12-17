"""应用入口。按阶段逐层打开能力，未到的阶段不创建对应连接。

M00 只注册健康检查。
M01 起注册会话和旅行，并连接数据库与 Redis。
M02 起注册模型网关。fixture 不创建真实模型客户端。
M03 起注册对话、人设和 Postgres 检查点。
"""
import logging  # 启动日志只打阶段和配置摘要，不打密钥
import os  # 未传入 env 时，从进程环境读取数据库和 Redis 地址
import re  # 环境名只允许字母、数字、下划线和短横线
import uuid  # 错误响应里的 request_id 每次新生成，不复用业务编号
from dataclasses import dataclass  # Runtime 是挂在应用上的一组运行期对象
from pathlib import Path  # 配置、追踪文件和私有目录都用路径

from fastapi import FastAPI, Request  # Request 供异常处理器签名使用
from fastapi.responses import JSONResponse  # 业务错误统一返回 JSON，不用 HTML

from app.api.health import router as health_router  # 三个健康检查，任何阶段都有
from app.api.sessions import router as session_router  # 登录和退出，M01 起
from app.api.trips import router as trip_router  # 空旅行的创建和读取，M01 起
from app.core.settings import ROOT, Summary, load_settings  # ROOT 是项目根；Summary 不含密钥
from app.db.engine import make_engine  # SQLAlchemy 引擎，连接串在运行期对象上，不写进日志
from app.services.cache import make_redis  # Redis 客户端，键名带环境前缀
from app.services.trips import TripError  # 业务错误：状态码、错误码、是否可重试

# 进程级日志格式。消息本身仍由各模块决定，这里只统一级别和前缀
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")


@dataclass
class Runtime:
    """一个阶段所需的运行期依赖。后面的字段有默认值，M01 不必填模型和图。"""
    environment: str  # fixture、live，或测试用的 alt。会进库里的每一行
    database_url: str  # 应用角色的连接串。只在进程内使用
    redis_url: str  # 本项目 Redis。不使用别的系统的 6379
    session_secret: str  # 用来给缓存键做 HMAC，不写进响应
    private_dir: Path  # 旅行标记文件的根目录，权限 0700
    engine: object  # 数据库引擎
    redis: object  # Redis 客户端
    profile: str = "fixture"  # fixture 禁止出网；live 才允许白名单主机
    catalog: object = None  # M02 起：模型名、额度和追踪路径
    transport: object = None  # M02 起：fixture 固定回复，或 live 的千问客户端
    trace_path: Path | None = None  # 本地 JSONL 追踪文件
    pauses: list | None = None  # 测试记录重试等待，fixture 不真的睡
    exporter: object = None  # 只有 live 才挂 LangSmith 导出
    personas: dict | None = None  # M03 起：两种角色的称呼和例句
    graph: object = None  # M03 起：只保存引用的 LangGraph
    pool: object = None  # 检查点专用连接池，关闭应用时要单独关掉
    clock: object = None  # 测试可注入的时钟。空则用上海当前时间


def create_app(
    config_path: Path | None = None,
    env: dict[str, str] | None = None,
    use_dotenv: bool = True,
    transport=None,
    trace_path: Path | None = None,
) -> FastAPI:
    """作用：按配置阶段组装应用。测试可注入环境和传输，不改默认阶段。
    输入：config_path 为 ini；env 为环境变量；use_dotenv 决定是否读 .env；transport 可替换模型传输；trace_path 可改追踪文件。
    输出：FastAPI 应用。
    """
    summary: Summary = load_settings(config_path, env, use_dotenv=use_dotenv)  # 自检失败会在这里抛出
    # 关闭自带文档页，避免未登录就能看到接口形状
    app = FastAPI(title="TripMate", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.summary = summary  # 健康检查读阶段和 profile
    app.state.runtime = None  # M00 没有数据库运行期；就绪检查会走延期分支
    app.include_router(health_router)  # /health、/health/live、/health/ready
    if int(summary.stage[1:]) >= 1:
        # M01 以及更高阶段都需要会话、旅行、数据库和 Redis
        source = env if env is not None else dict(os.environ)  # 测试传入的 env 优先于进程环境
        environment = source.get("TM_ENVIRONMENT", summary.profile)  # 不传时环境名等于 profile
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", environment):
            raise ValueError("environment")  # 环境名会进 Redis 键和目录，非法字符直接拒绝启动
        runtime = Runtime(
            environment=environment,
            database_url=source["DATABASE_URL"],  # 缺这三项时，M01 的配置自检已经先失败
            redis_url=source["REDIS_URL"],
            session_secret=source["TM_SESSION_SECRET"],
            private_dir=ROOT / "var" / "v5" / "private",  # 与配置里的私有目录约定一致
            engine=make_engine(source["DATABASE_URL"]),
            redis=make_redis(source["REDIS_URL"]),
        )
        app.state.runtime = runtime
        app.include_router(session_router)  # /api/v1/sessions
        app.include_router(trip_router)  # /api/v1/trips
        if int(summary.stage[1:]) >= 2:
            # 延迟导入：M00/M01 启动时不加载模型传输，也不读取供应商密钥
            from app.ai.catalog import load_catalog
            from app.ai.trace import export_langsmith
            from app.ai.transport import FixtureTransport, LiveTransport

            catalog = load_catalog(Path(summary.config_path), ROOT)  # 模型名和额度来自 ini
            if transport is None:
                # 测试可以传入脚本化传输。否则 live 才构造千问客户端，fixture 用固定回复
                transport = LiveTransport(source["DASHSCOPE_BASE_URL"], source["DASHSCOPE_API_KEY"]) if summary.profile == "live" else FixtureTransport()
            runtime.profile = summary.profile
            runtime.catalog = catalog
            runtime.transport = transport
            runtime.trace_path = Path(trace_path) if trace_path else catalog.trace_path  # 测试把追踪写到临时目录
            runtime.pauses = []  # 重试等待记在这里。fixture 不调用 asyncio.sleep
            runtime.exporter = export_langsmith if summary.profile == "live" else None  # fixture 不创建 LangSmith 客户端
            from app.api.runs import router as runs_router

            app.include_router(runs_router)  # POST /api/v1/runs，模型网关的直接入口
        if int(summary.stage[1:]) >= 3:
            # M03 的检查点使用独立连接池。业务 SQL 仍走上面的 SQLAlchemy 引擎
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            from langgraph.checkpoint.postgres import PostgresSaver

            from app.agents.companion.graph import build_graph
            from app.agents.companion.persona import load_personas

            pool = ConnectionPool(
                conninfo=source["DATABASE_URL"],  # 应用角色连接。建表已在迁移里用超级用户完成
                min_size=1,  # 至少留一条连接，避免第一次对话再握手
                max_size=4,  # 对话检查点的并发上限，不和业务连接池抢满数据库
                kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
                open=True,  # 创建时就打开。表不存在会在第一次写入时报错，而不是静默丢状态
            )
            runtime.pool = pool
            runtime.personas = load_personas(Path(summary.config_path))  # 两种角色的例句和称呼
            runtime.graph = build_graph(PostgresSaver(pool))  # 图只记住引用，检查点落在 Postgres
            from app.api.turns import router as turns_router

            app.include_router(turns_router)  # /turns、/threads、提醒和授权

    @app.exception_handler(TripError)
    async def trip_error(_request: Request, exc: TripError):
        """作用：把业务错误收成统一的 JSON，不回显用户输入。
        输入：_request 为当前请求；exc 为 TripError。
        输出：带状态码和错误码的 JSON 响应。
        """
        # 业务错误统一成这个形状。request_id 只用于对照日志，不回显用户输入
        return JSONResponse(
            status_code=exc.status,
            content={"error": {"code": exc.code, "retryable": exc.retryable, "request_id": str(uuid.uuid4())}},
        )

    return app


app = create_app()  # 导入本模块即按当前环境启动。默认 ini 仍是 M00，不会连模型
