"""记账扩展：支持计划外自由消费与消费标题/分类。"""
import subprocess
from pathlib import Path

revision = "0017_expense_ledger"
down_revision = "0016_session_memory"
branch_labels = None
depends_on = None


def _psql(sql: str) -> None:
    """作用：用容器内 psql 执行迁移 SQL。
    输入：sql 为 SQL 文本。
    输出：无。
    """
    subprocess.run(
        ["docker", "exec", "-i", "tripmate_postgres", "psql", "-U", "postgres", "-d", "tripmate", "-v", "ON_ERROR_STOP=1"],
        input=sql,
        text=True,
        check=True,
        capture_output=True,
    )


def upgrade() -> None:
    """作用：扩展支出表字段。"""
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """作用：回退支出表字段扩展。"""
    _psql(
        "ALTER TABLE app.trip_expenses DROP COLUMN IF EXISTS category;"
        "ALTER TABLE app.trip_expenses DROP COLUMN IF EXISTS title;"
    )
