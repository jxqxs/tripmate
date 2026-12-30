"""健康检查。只读进程状态，不访问模型和供应商。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app.core import net
from app.db.engine import database_ready
from app.notices import public_notices
from app.services.cache import redis_ready

router = APIRouter()


@router.get("/health", response_class=HTMLResponse)
def health_page(request: Request):
    """作用：返回给人看的健康页，只含阶段和外部请求次数。
    输入：request 为当前请求，用来读应用上的阶段。
    输出：HTML 响应。
    """
    summary = request.app.state.summary
    body = (
        "<!doctype html><meta charset=utf-8><title>TripMate 健康</title>"
        f"<p>进程正常</p><p>阶段 {summary.stage} · {summary.profile}</p>"
        f"<p>外部请求 {net.external_requests}</p>"
    )
    return HTMLResponse(body)


@router.get("/api/v1/notices")
def notices(request: Request):
    """作用：返回地图、字体、隐私和费用告知。不需要登录。
    输入：request 读取阶段摘要。
    输出：告知字典。
    """
    return public_notices(getattr(request.app.state, "summary", None), getattr(request.app.state, "runtime", None))


@router.get("/health/live")
def live():
    """作用：报告进程存活，并带上已经放行的外部请求次数。
    输入：无。
    输出：含 status 和 external_requests 的字典。
    """
    return {"status": "live", "external_requests": net.external_requests}


@router.get("/health/ready")
def ready(request: Request):
    """作用：报告能否就绪。M00 延期；数据库不可用为 503；只缺 Redis 为降级。
    输入：request 为当前请求。
    输出：JSON 响应。
    """
    summary = request.app.state.summary
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is None:
        return {
            "status": "ready",
            "stage": summary.stage,
            "profile": summary.profile,
            "art": summary.art,
            "external_requests": net.external_requests,
            "dependencies": "deferred_until_m01",
        }
    database = "ok" if database_ready(runtime.database_url) else "down"
    cache = "ok" if redis_ready(runtime.redis) else "down"
    if database == "down":
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "database": database, "redis": cache, "code": "DEPENDENCY_UNAVAILABLE", "retryable": True},
        )
    status = "ready" if cache == "ok" else "degraded"
    return {"status": status, "database": database, "redis": cache, "external_requests": net.external_requests}
