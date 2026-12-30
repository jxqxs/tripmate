"""M06 Tuniu OAuth client and token tables

Revision ID: 0007_m06_oauth
Revises: 0006_m06
Create Date: 2026-12-18
"""
import subprocess  # 迁移通过数据库容器里的 psql 执行
from pathlib import Path  # 同名 SQL 与本文件放在一起

revision = "0007_m06_oauth"  # 本修订编号
down_revision = "0006_m06"  # 接在工具回执表之后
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
    """作用：建立途牛客户端注册表和用户令牌表。
    输入：无。
    输出：无。
    """
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))  # 执行同名 SQL


def downgrade() -> None:
    """作用：删除途牛 OAuth 表，并去掉连接表上新增的列。
    输入：无。
    输出：无。
    """
    _psql(
        """
        DROP TABLE IF EXISTS app.oauth_tokens;  -- 先删用户令牌
        DROP TABLE IF EXISTS app.oauth_clients;  -- 再删客户端注册
        ALTER TABLE app.tool_connections DROP COLUMN IF EXISTS resource;  -- 去掉资源列
        ALTER TABLE app.tool_connections DROP COLUMN IF EXISTS issuer;  -- 去掉签发方
        ALTER TABLE app.tool_connections DROP COLUMN IF EXISTS scopes;  -- 去掉授权范围
        """
    )
