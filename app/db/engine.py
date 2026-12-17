"""应用数据库连接。调用方在事务内设置用户和环境，行级安全据此过滤。"""
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


def make_engine(database_url: str) -> Engine:
    """作用：按地址创建数据库引擎，并换成 psycopg 驱动。
    输入：database_url 为数据库地址。
    输出：SQLAlchemy 引擎。
    """
    url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(url, pool_pre_ping=True, pool_size=4, max_overflow=4)


def database_ready(database_url: str) -> bool:
    """作用：打开一条短连接确认数据库能响应。失败时不带出地址。
    输入：database_url 为数据库地址。
    输出：能查询为 True，否则 False。
    """
    engine = make_engine(database_url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
    finally:
        engine.dispose()
