"""应用入口。按阶段逐层打开能力，未到的阶段不创建对应连接。

M00 只注册健康检查。
M01 起注册会话和旅行，并连接数据库与 Redis。
M02 起注册模型网关。fixture 不创建真实模型客户端。
M03 起注册对话、人设和 Postgres 检查点。
M04 起注册资料导入和检索。
M05 起注册记忆确认、更正和删除。
M06 起注册旅行查询、规则计算和共享快照。
M07 起注册行程提案、确认提交、到访和实付。
M08 起注册现场奇遇、盲盒揭晓和成就。
M09 起注册照片整理、看图许可和独立事件。
M10 起注册混合手账、增强作业和 PNG 导出。
M11 起注册删除清理、能力清单和混合意图。
"""
import logging  # 启动日志只打阶段和配置摘要，不打密钥
import os  # 未传入 env 时，从进程环境读取数据库和 Redis 地址
import re  # 环境名只允许字母、数字、下划线和短横线
import uuid  # 错误响应里的 request_id 每次新生成，不复用业务编号
from dataclasses import dataclass, replace  # Runtime 是挂在应用上的一组运行期对象；live 可临时打开生图
from pathlib import Path  # 配置、追踪文件和私有目录都用路径

from fastapi import FastAPI, Request  # Request 供异常处理器签名使用
from fastapi.responses import JSONResponse  # 业务错误统一返回 JSON，不用 HTML
from starlette.middleware.trustedhost import TrustedHostMiddleware  # 只放行本机和已登记回调主机
from urllib.parse import urlsplit  # 从回调地址取出主机名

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
    config_path: str = ""  # M04 起：检索参数从这份配置读取
    memory_enabled: bool = False  # M05 起：对话回读和回答使用已确认记忆
    map_key: str = ""  # M06 live 才填高德 Key。不写进日志和响应
    tool_fault: str | None = None  # 测试注入的供应商故障
    upstream_calls: dict | None = None  # 适配器实际调用次数
    discovered_tools: list | None = None  # 测试注入的远端工具清单
    tool_ttl_s: int | None = None  # 测试可缩短工具缓存时间
    oauth_vault_key: str = ""  # 途牛令牌保管密钥。不写进日志和响应
    tuniu_redirect: str = ""  # 已登记的途牛回调地址
    tuniu_enable: str = ""  # 临时环境覆盖，不改 config.ini
    tuniu_http: object = None  # 测试注入的途牛假传输
    tuniu_force: object = None  # 测试可强制打开模拟途牛链路
    blocked_tools: list | None = None  # 最近一次清单里被阻断的工具
    polish_transport: object = None  # fixture 档也可单独走对话口润色，不把整站改成 live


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
            if str(source.get("TM_ART_ENABLE") or "").strip().lower() in {"1", "true", "yes"}:
                catalog = replace(catalog, art_enabled=True)  # 临时打开，不改 config.ini
            if transport is None:
                # 测试可以传入脚本化传输。否则 live 才构造千问客户端，fixture 用固定回复
                art_dir = runtime.private_dir / environment / "art"  # 生图只写当前环境的私有目录
                if summary.profile == "live":
                    transport = LiveTransport(source["DASHSCOPE_BASE_URL"], source["DASHSCOPE_API_KEY"], art_dir)
                else:
                    transport = FixtureTransport()
                    base = (source.get("DASHSCOPE_BASE_URL") or "").strip()
                    key = (source.get("DASHSCOPE_API_KEY") or "").strip()
                    if base and key:
                        live = LiveTransport(base, key, art_dir)
                        runtime.polish_transport = live  # 润色和视觉提示词走对话口
                        runtime.art_transport = live  # 手账背景走生图口，不改 ini 开关
            if source.get("TM_ART_RESERVE_FEN"):
                runtime.art_reserve_fen = int(source["TM_ART_RESERVE_FEN"])  # 单次预留分，仍受页内上限约束
            if source.get("TM_ART_MAX_FEN"):
                runtime.art_max_fen = int(source["TM_ART_MAX_FEN"])  # 试用可放到两次生图，不改 ini
            if str(source.get("TM_ART_PRICE_VERIFIED") or "").strip().lower() in {"1", "true", "yes"}:
                runtime.art_price_verified = True  # 测试或联调声明已核价，不写入 ini
            runtime.profile = summary.profile
            stamp = str(source.get("TM_FIXTURE_CLOCK") or "").strip()
            if stamp:
                from datetime import datetime
                from zoneinfo import ZoneInfo

                frozen = datetime.fromisoformat(stamp)
                if frozen.tzinfo is None:
                    frozen = frozen.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                runtime.clock = lambda moment=frozen: moment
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
        if int(summary.stage[1:]) >= 4:
            runtime.config_path = summary.config_path  # 检索门槛和切片长度从当前配置读取
            from app.api.knowledge import router as knowledge_router

            app.include_router(knowledge_router)  # /knowledge/import、/search 和证据卡
        if int(summary.stage[1:]) >= 5:
            runtime.memory_enabled = True  # 打开记忆后，删除的旧值不能再从对话里读回
            runtime.config_path = summary.config_path  # 记忆阶段同样保留配置路径
            from app.api.memories import router as memory_router

            app.include_router(memory_router)  # /memories 的确认、更正、删除和问答
        if int(summary.stage[1:]) >= 6:
            runtime.config_path = summary.config_path  # 工具缓存时间和开关从当前配置读取
            runtime.map_key = source.get("AMAP_WEB_KEY", "") if summary.profile == "live" else ""  # fixture 不持有地图密钥
            runtime.oauth_vault_key = source.get("TM_OAUTH_VAULT_KEY", "") if summary.profile == "live" else ""  # fixture 不持有保管密钥
            runtime.tuniu_redirect = source.get("TM_TUNIU_REDIRECT_URI", "") if summary.profile == "live" else ""  # 回调地址只在 live 使用
            runtime.tuniu_enable = source.get("TM_TUNIU_ENABLE", "")  # 临时打开途牛，默认仍看 ini
            runtime.upstream_calls = {}  # 从零开始计适配器调用
            runtime.discovered_tools = []  # 默认没有额外远端工具
            runtime.blocked_tools = []  # 默认没有被阻断的远端工具
            from app.api.lookups import router as lookup_router
            from app.api.oauth_page import router as oauth_page_router  # 同一 HTTPS 源上的登录授权页

            app.include_router(lookup_router)  # /lookups、规则、快照和途牛连接入口
            app.include_router(oauth_page_router)  # /oauth/tuniu，给浏览器用
            redirect_host = urlsplit(runtime.tuniu_redirect).hostname if runtime.tuniu_redirect else ""  # 隧道或正式回调主机
            if redirect_host:
                app.add_middleware(
                    TrustedHostMiddleware,
                    allowed_hosts=["127.0.0.1", "localhost", "testserver", redirect_host],
                )  # 不使用任意来源通配符
        if int(summary.stage[1:]) >= 7:
            from app.api.plans import router as plan_router  # 提案、确认和到访

            app.include_router(plan_router)  # /plan、/proposals、/events、/expenses
        if int(summary.stage[1:]) >= 8:
            from app.api.quests import router as quest_router  # 奇遇、素材和徽章

            app.include_router(quest_router)  # /quests、/badges，盲盒不写计划
        if int(summary.stage[1:]) >= 9:
            from app.api.media import router as media_router  # 上传、预览和看图许可

            app.include_router(media_router)  # /media、/events、/visits
        if int(summary.stage[1:]) >= 10:
            from app.api.journals import router as journal_router  # 基础页、增强和导出

            runtime.journal_story_enabled = True  # 对话里的随行记录只在手账阶段打开
            app.include_router(journal_router)  # /journals、/jobs
        if int(summary.stage[1:]) >= 11:
            from app.api.privacy import router as privacy_router  # 删除、清理和混合意图

            app.include_router(privacy_router)  # /privacy、/intents、DELETE /trips
            if str(__import__("os").environ.get("TM_QA_EVENTS") or "") == "1":
                from app.api.qa_events import router as qa_events_router

                app.include_router(qa_events_router)

    @app.exception_handler(TripError)
    async def trip_error(_request: Request, exc: TripError):
        """作用：把业务错误收成统一的 JSON，不回显用户输入。
        输入：_request 为当前请求；exc 为 TripError。
        输出：带状态码和错误码的 JSON 响应。
        """
        # 业务错误统一成这个形状。request_id 只用于对照日志，不回显用户输入
        error = {"code": exc.code, "retryable": exc.retryable, "request_id": str(uuid.uuid4())}
        if isinstance(getattr(exc, "details", None), dict) and exc.details:
            error["details"] = exc.details
        return JSONResponse(status_code=exc.status, content={"error": error})

    return app


app = create_app()  # 导入本模块即按当前环境启动。默认 ini 仍是 M00，不会连模型
