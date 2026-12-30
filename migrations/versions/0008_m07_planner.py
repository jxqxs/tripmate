"""M07 planner tables

Revision ID: 0008_m07
Revises: 0007_m06_oauth
Create Date: 2026-12-21
"""
import subprocess  # 迁移通过数据库容器里的 psql 执行
from pathlib import Path  # 同名 SQL 与本文件放在一起

revision = "0008_m07"  # 本修订编号
down_revision = "0007_m06_oauth"  # 接在途牛令牌表之后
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
    """作用：建立行程版本、提案、事件和支出表。
    输入：无。
    输出：无。
    """
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))  # 执行同名 SQL


def downgrade() -> None:
    """作用：删除 M07 新增的四张表。
    输入：无。
    输出：无。
    """
    _psql(
        """
        DROP TABLE IF EXISTS app.trip_expenses;  -- 先删支出
        DROP TABLE IF EXISTS app.trip_events;  -- 再删事件
        DROP TABLE IF EXISTS app.plan_proposals;  -- 再删提案
        DROP TABLE IF EXISTS app.plan_versions;  -- 最后删版本
        """
    )
