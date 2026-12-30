"""M03 companion threads

Revision ID: 0003_m03
Revises: 0002_m02
Create Date: 2026-12-18
"""
import subprocess
from pathlib import Path

revision = "0003_m03"
down_revision = "0002_m02"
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


def _admin_url() -> str:
    """作用：从 docker.env 拼出检查点建表用的超级用户地址。
    输入：无。读取当前目录的 docker.env。
    输出：数据库地址。不写入日志。
    """
    vals: dict[str, str] = {}
    for line in Path("docker.env").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            vals[key] = value
    return f"postgresql://postgres:{vals['POSTGRES_PASSWORD']}@127.0.0.1:5433/tripmate"


def upgrade() -> None:
    """作用：执行对话表脚本，并初始化检查点表后授权给应用用户。
    输入：无。
    输出：无。
    """
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))
    from langgraph.checkpoint.postgres import PostgresSaver

    with PostgresSaver.from_conn_string(_admin_url()) as saver:
        saver.setup()
    _psql(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON "
        "checkpoints, checkpoint_blobs, checkpoint_writes, checkpoint_migrations TO tripmate"
    )


def downgrade() -> None:
    """作用：删除 M03 的对话和提醒表。
    输入：无。
    输出：无。
    """
    _psql(
        "DROP TABLE IF EXISTS app.reminders, app.consents, app.proposals, app.fact_cards, "
        "app.summaries, app.turns, app.messages, app.threads"
    )
