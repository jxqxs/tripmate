"""M02 usage ledger

Revision ID: 0002_m02
Revises: 0001_m01
Create Date: 2026-12-18
"""
import subprocess
from pathlib import Path

revision = "0002_m02"
down_revision = "0001_m01"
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
    """作用：执行 M02 的用量表脚本。
    输入：无。
    输出：无。
    """
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """作用：删除用量表。
    输入：无。
    输出：无。
    """
    _psql(
        "DROP TABLE IF EXISTS app.usage_ledger, app.usage_holds, app.daily_usage, app.run_budgets"
    )
