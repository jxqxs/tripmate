"""M06 tool connections and lookup receipts

Revision ID: 0006_m06
Revises: 0005_m05
Create Date: 2026-12-18
"""
import subprocess  # 迁移通过数据库容器里的 psql 执行
from pathlib import Path  # 同名 SQL 与本文件放在一起

revision = "0006_m06"  # 本修订编号
down_revision = "0005_m05"  # 接在记忆表之后
branch_labels = None  # 不分支
depends_on = None  # 无额外依赖


def _psql(sql: str) -> None:
    """作用：把 SQL 交给数据库容器里的 psql 执行。
    输入：sql 为要执行的脚本。
    输出：无。失败时抛出子进程错误。
    """
    subprocess.run(
        ["docker", "exec", "-i", "tripmate_postgres", "psql", "-U", "postgres", "-d", "tripmate", "-v", "ON_ERROR_STOP=1"],  # 超级用户建表
        input=sql,  # 脚本从标准输入送入
        text=True,  # 按文本传递
        check=True,  # 出错即停
        capture_output=True,  # 不把数据库输出打到终端
    )


def upgrade() -> None:
    """作用：建立工具连接和查询回执表。
    输入：无。
    输出：无。
    """
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))  # 执行同名 SQL


def downgrade() -> None:
    """作用：删除 M06 的连接和回执表。
    输入：无。
    输出：无。
    """
    _psql("DROP TABLE IF EXISTS app.lookup_receipts, app.tool_connections")  # 先删回执再删连接
