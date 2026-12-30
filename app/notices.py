"""公开上线前的地图、字体、隐私与费用告知。不含密钥，不宣称未核能力。"""
from pathlib import Path

from app.journal.render import FONTS

NOTICE_VERSION = "5.0-invite"

FONT_LICENSE = {
    "MaShanZheng-Regular.ttf": {"family": "Ma Shan Zheng", "license": "SIL Open Font License 1.1", "use": "手账导出手写体"},
    "NotoSansCJK-Regular.ttc": {"family": "Noto Sans CJK", "license": "SIL Open Font License 1.1", "use": "缺手写体时的中文回退"},
    "wqy-microhei.ttc": {"family": "文泉驿微米黑", "license": "Apache License 2.0 / GPL", "use": "缺手写体时的中文回退"},
    "wqy-zenhei.ttc": {"family": "文泉驿正黑", "license": "GPL", "use": "缺手写体时的中文回退"},
    "uming.ttc": {"family": "AR PL UMing", "license": "AR PHNGR UMing", "use": "缺手写体时的中文回退"},
    "DejaVuSans.ttf": {"family": "DejaVu Sans", "license": "Bitstream Vera / DejaVu", "use": "缺中文时回退，不能作为中文成品字体"},
}

UI_FONTS = [
    {"family": "Noto Sans SC", "license": "SIL Open Font License 1.1", "source": "fonts.googleapis.com", "use": "界面正文字体"},
    {"family": "Ma Shan Zheng", "license": "SIL Open Font License 1.1", "source": "fonts.googleapis.com", "use": "界面手写标题与手账导出"},
]


def _installed_fonts() -> list[dict]:
    """作用：列出本机实际存在的导出字体。
    输入：无。
    输出：字体记录。不存在的路径不算已安装。
    """
    found = []
    for path in FONTS:
        item = Path(path)
        meta = FONT_LICENSE.get(item.name, {"family": item.stem, "license": "unknown", "use": "手账导出"})
        found.append({**meta, "path": str(item), "installed": item.is_file(), "cjk": "DejaVu" not in item.name})
    return found


def public_notices(summary=None, runtime=None) -> dict:
    """作用：返回可对外出示的使用权与隐私告知。
    输入：summary 为启动摘要，可空。
    输出：告知字典。不包含密钥和连接串。
    """
    fonts = _installed_fonts()
    cjk = any(item["installed"] and item["cjk"] for item in fonts)
    stage = getattr(summary, "stage", None)
    profile = getattr(summary, "profile", None)
    art = getattr(summary, "art", None)
    clock = getattr(runtime, "clock", None)
    moment = clock() if callable(clock) else None
    demo = str(profile or "") in {"", "demo"}
    trial_create = "新建行程（可载入青禾市样例）" if demo else "新建行程"
    return {
        "version": NOTICE_VERSION,
        "invited_only": True,
        "map": {
            "client_tiles": False,
            "js_api": False,
            "tile_cache": False,
            "display": "行程页只提供文字路线，界面写明地图暂不可用。未配置客户端地图凭证，不展示底图。",
            "server_rest": "高德 Web 服务 REST：天气、地点、周边、详情、步行。坐标系 GCJ-02。",
            "response_cache": "Redis 只缓存接口 JSON，不缓存地图瓦片。",
            "mcp": "高德 MCP 未宣称可用。",
        },
        "fonts": {
            "export": fonts,
            "ui": UI_FONTS,
            "cjk_ready": cjk,
            "missing_cjk_action": "导出标 FONT_MISSING，禁止静默裁切；界面仍用已声明的 OFL 字体。",
        },
        "images": {
            "user_photos": "仅登录用户私有读取，导出 PNG 不附带原图坐标。",
            "vision": "默认关闭。未授权不进入传输层。",
            "art": "默认关闭。未核价不发送。单次预留上限 60 分、最多 2 次。",
        },
        "privacy": {
            "location_default": False,
            "vision_default": False,
            "memory_default": False,
            "nudge_default": False,
            "logs": "日志与追踪禁止原文、图片、坐标、直接身份和密钥。",
            "delete": "删除后立即禁止召回。活动存储 24 小时内清理。备份最多 7 天轮换。",
            "google_fonts": "浏览器可能向 fonts.googleapis.com 与 fonts.gstatic.com 请求界面字体。",
            "external_retention": "撤回授权只能阻止以后的调用，已经下载的文件无法远程收回。",
        },
        "scope": {
            "no_booking": True,
            "no_payment_proxy": True,
            "no_price_promise": True,
            "manual_fill_ok": True,
            "stage": stage,
            "profile": profile,
            "art": art,
        },
        "fees": {
            "currency": "CNY",
            "art_max_fen": 60,
            "art_max_attempts": 2,
            "unknown_billing": "先对账，不把缺失记成免费。",
        },
        "trial": {
            "script": ["登录并阅读本告知", trial_create, "改掉一个未锁定活动", "写一句手账并导出 1080×1440 PNG"],
            "success": "独立完成新建、改活动、导出手账",
            "target": "5 人中至少 4 人完成。本告知不代替真人试用结果。",
        },
        "business_now": moment.isoformat() if moment is not None else "",
        "timezone": "Asia/Shanghai",
    }
