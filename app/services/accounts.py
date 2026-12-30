"""账号与会话。密码用 Argon2id，会话标识只存哈希。"""
import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

HASHER = PasswordHasher()
SESSION_DAYS = 7


def provision_user(engine: Engine, username: str, password: str) -> uuid.UUID:
    """作用：经安全函数创建用户。口令只存 Argon2id 哈希。
    输入：engine 为数据库；username 为用户名；password 为明文口令，只在哈希前使用。
    输出：新用户编号。
    """
    digest = HASHER.hash(password)
    with engine.begin() as conn:
        user_id = conn.execute(
            text("SELECT app.provision_user(:username, :password_hash)"),
            {"username": username, "password_hash": digest},
        ).scalar_one()
    return uuid.UUID(str(user_id))


def authenticate(engine: Engine, username: str, password: str) -> uuid.UUID | None:
    """作用：核对用户名和口令。不符时不说明账号是否存在。
    输入：engine 为数据库；username 为用户名；password 为明文口令。
    输出：用户编号。失败时为空。
    """
    with engine.begin() as conn:
        row = conn.execute(text("SELECT * FROM app.user_credentials(:username)"), {"username": username}).mappings().first()
    if row is None:
        return None
    try:
        HASHER.verify(row["password_hash"], password)
    except VerifyMismatchError:
        return None
    return uuid.UUID(str(row["id"]))


def open_session(conn: Connection, owner_id: uuid.UUID) -> tuple[str, str]:
    """作用：插入一条未撤销会话。库里只存哈希。
    输入：conn 为已设置用户上下文的事务；owner_id 为用户编号。
    输出：会话原文和 CSRF 原文。
    """
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    conn.execute(
        text(
            """
            INSERT INTO app.sessions (id, owner_id, secret_hash, csrf_hash, expires_at)
            VALUES (:id, :owner_id, :secret_hash, :csrf_hash, :expires_at)
            """
        ),
        {
            "id": uuid.uuid4(),
            "owner_id": owner_id,
            "secret_hash": hashlib.sha256(token.encode()).hexdigest(),
            "csrf_hash": hashlib.sha256(csrf.encode()).hexdigest(),
            "expires_at": datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS),
        },
    )
    return token, csrf


def lookup_session(engine: Engine, token: str) -> tuple[uuid.UUID, str] | None:
    """作用：用会话原文的哈希找回用户。
    输入：engine 为数据库；token 为 Cookie 里的会话原文。
    输出：用户编号和 CSRF 哈希。无效时为空。
    """
    digest = hashlib.sha256(token.encode()).hexdigest()
    with engine.begin() as conn:
        row = conn.execute(text("SELECT * FROM app.session_owner(:secret_hash)"), {"secret_hash": digest}).mappings().first()
    if row is None:
        return None
    return uuid.UUID(str(row["owner_id"])), row["csrf_hash"]


def revoke_session(conn: Connection, token: str) -> None:
    """作用：把这条会话标成已撤销。
    输入：conn 为事务；token 为会话原文。
    输出：无。
    """
    digest = hashlib.sha256(token.encode()).hexdigest()
    conn.execute(
        text("UPDATE app.sessions SET revoked_at = now() WHERE secret_hash = :secret_hash AND revoked_at IS NULL"),
        {"secret_hash": digest},
    )


def csrf_matches(csrf_header: str, csrf_hash: str) -> bool:
    """作用：比较请求头里的 CSRF 和库里的哈希。
    输入：csrf_header 为请求头原文；csrf_hash 为库存哈希。
    输出：一致为 True。
    """
    actual = hashlib.sha256(csrf_header.encode()).hexdigest()
    return secrets.compare_digest(actual, csrf_hash)
