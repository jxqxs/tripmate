"""读取配置并生成不含秘密值的摘要。"""
import hashlib
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from app.core.ini_check import CheckError, check

log = logging.getLogger("tripmate.config")
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "document" / "config.ini"


@dataclass(frozen=True)
class Summary:
    stage: str
    profile: str
    art: str
    config_path: str
    config_digest: str
    routes: tuple[str, ...]


def load_settings(config_path: Path | None = None, env: dict[str, str] | None = None, use_dotenv: bool = True) -> Summary:
    """作用：加载并检查配置。可选把 .env 填入尚未设置的环境变量。
    输入：config_path 为 ini，可空；env 为环境变量，可空；use_dotenv 决定是否读 .env。
    输出：Summary。配置不合法时抛出 CheckError，消息只有类别。
    """
    path = Path(config_path or os.environ.get("TRIPMATE_CONFIG", DEFAULT_CONFIG))
    if env is None and use_dotenv:
        load_dotenv(path.parent / ".env", override=False)
        env = dict(os.environ)
    elif env is None:
        env = dict(os.environ)
    try:
        stage, profile, art = check(str(path), env)
    except CheckError as exc:
        log.error("CONFIG_FAIL %s", exc)
        raise
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    summary = Summary(
        stage=stage,
        profile=profile,
        art=art,
        config_path=str(path),
        config_digest=digest,
        routes=("/health", "/health/live", "/health/ready"),
    )
    log.info("CONFIG_OK %s %s art=%s digest=%s", stage, profile, art, digest[:12])
    return summary
