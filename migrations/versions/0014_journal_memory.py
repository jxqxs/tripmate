"""Journal memory fields, capture switch and receipts

Revision ID: 0014_memory
Revises: 0013_story
Create Date: 2026-12-22
"""
import subprocess  # 迁移通过数据库容器里的 psql 执行
from pathlib import Path  # 同名 SQL 与本文件放在一起

revision = "0014_memory"  # 本修订编号
down_revision = "0013_story"  # 接在旅行记忆表之后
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
    """作用：补齐记忆字段、记录开关和回执表。
    输入：无。
    输出：无。
    """
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """作用：去掉本修订新增的表。列保留，避免误删已有记忆。
    输入：无。
    输出：无。
    """
    _psql("DROP TABLE IF EXISTS app.journal_receipts; DROP TABLE IF EXISTS app.journal_capture;")
