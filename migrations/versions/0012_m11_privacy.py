"""M11 privacy and mixed-intent tables

Revision ID: 0012_m11
Revises: 0011_m10
Create Date: 2026-12-21
"""
import subprocess  # 迁移通过数据库容器里的 psql 执行
from pathlib import Path  # 同名 SQL 与本文件放在一起

revision = "0012_m11"  # 本修订编号
down_revision = "0011_m10"  # 接在手账表之后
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
    """作用：建立清理请求、备份和根任务表。
    输入：无。
    输出：无。
    """
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """作用：删除 M11 新增表。
    输入：无。
    输出：无。
    """
    _psql(
        """
        DROP TABLE IF EXISTS app.root_runs;
        DROP TABLE IF EXISTS app.backups;
        DROP TABLE IF EXISTS app.privacy_items;
        DROP TABLE IF EXISTS app.privacy_requests;
        """
    )
