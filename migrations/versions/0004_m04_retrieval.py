"""M04 retrieval tables

Revision ID: 0004_m04
Revises: 0003_m03
Create Date: 2026-12-18
"""
import subprocess  # 迁移通过数据库容器里的 psql 执行，不把口令写进命令行
from pathlib import Path  # 同名 SQL 文件与本迁移放在一起

revision = "0004_m04"  # 本修订编号
down_revision = "0003_m03"  # 接在对话表之后
branch_labels = None  # 不分支
depends_on = None  # 无额外依赖


def _psql(sql: str) -> None:
    """作用：把 SQL 交给数据库容器里的 psql 执行。
    输入：sql 为要执行的脚本。
    输出：无。失败时抛出子进程错误。
    """
    subprocess.run(
        ["docker", "exec", "-i", "tripmate_postgres", "psql", "-U", "postgres", "-d", "tripmate", "-v", "ON_ERROR_STOP=1"],  # 超级用户建表，出错即停
        input=sql,  # 脚本从标准输入送入，避免把 SQL 写进进程列表以外的日志参数
        text=True,  # 按文本传递
        check=True,  # 非零退出码视为迁移失败
        capture_output=True,  # 不把数据库输出直接打到终端
    )


def upgrade() -> None:
    """作用：建立资料、切片、版本和地点规则。
    输入：无。
    输出：无。
    """
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))  # 执行同名 SQL


def downgrade() -> None:
    """作用：删除 M04 的资料表，并去掉账号上的角色列。
    输入：无。
    输出：无。
    """
    _psql(
        "DROP TABLE IF EXISTS app.chunks, app.documents, app.place_rules, app.knowledge_versions; "  # 先删依赖文档的切片
        "ALTER TABLE app.users DROP COLUMN IF EXISTS role"  # 角色列只属于本阶段
    )
