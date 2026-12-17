"""Alembic 使用数据库超级用户建表。连接串只在进程内拼装，不写入日志。"""
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, pool

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def admin_url() -> str:
    """作用：从本机 docker.env 拼出迁移用的超级用户地址。
    输入：无。读取当前目录的 docker.env。
    输出：数据库地址。不写入日志。
    """
    vals: dict[str, str] = {}
    for line in Path("docker.env").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            vals[key] = value
    return f"postgresql+psycopg://postgres:{vals['POSTGRES_PASSWORD']}@127.0.0.1:5433/tripmate"


def run_migrations_online() -> None:
    """作用：连上数据库并执行迁移。
    输入：无。地址来自 admin_url。
    输出：无。
    """
    connectable = create_engine(admin_url(), poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()


def run_migrations_offline() -> None:
    """作用：只生成 SQL，不连接数据库。
    输入：无。
    输出：无。
    """
    context.configure(url="postgresql+psycopg://postgres@127.0.0.1:5433/tripmate", literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
