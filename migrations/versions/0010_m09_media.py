"""M09 media tables

Revision ID: 0010_m09
Revises: 0009_m08
Create Date: 2026-12-21
"""
import subprocess  # 迁移通过数据库容器里的 psql 执行
from pathlib import Path  # 同名 SQL 与本文件放在一起

revision = "0010_m09"  # 本修订编号
down_revision = "0009_m08"  # 接在奇遇表之后
branch_labels = None
depends_on = None


def _psql(sql: str) -> None:
    """作用：把 SQL 交给数据库容器里的 psql 执行。
    输入：sql 为要执行的脚本。
    输出：无。失败时抛出子进程错误。
    """
    subprocess.run(
        ["docker", "exec", "-i", "tripmate_postgres", "psql", "-U", "postgres", "-d", "tripmate", "-v", "ON_ERROR_STOP=1"],
        input=sql,
        text=True,
        check=True,
        capture_output=True,
    )


def upgrade() -> None:
    """作用：建立媒体、事件、看图作业和说明表。
    输入：无。
    输出：无。
    """
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """作用：删除 M09 新增表。
    输入：无。
    输出：无。
    """
    _psql(
        """
        DROP TABLE IF EXISTS app.media_captions;
        DROP TABLE IF EXISTS app.analyze_jobs;
        DROP TABLE IF EXISTS app.life_events;
        DROP TABLE IF EXISTS app.media;
        """
    )
