"""空旅行与幂等。归属只来自已验证会话，环境来自服务配置。"""
import hashlib
import hmac
import json
import secrets
import uuid
from pathlib import Path

from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from app.services.accounts import csrf_matches, lookup_session, open_session, revoke_session

SCOPE = "trip.create"


class TripError(Exception):
    def __init__(self, status: int, code: str, retryable: bool = False, details: dict | None = None):
        """作用：记下业务错误的状态码、错误码和是否可重试。
        输入：status 为 HTTP 状态；code 为错误码；retryable 表示调用方可稍后重试；
        details 为可选的补充事实（如刷新后的新选项），不得包含他人数据。
        输出：无。
        """
        self.status = status
        self.code = code
        self.retryable = retryable
        self.details = details


def bind_user(conn, owner_id: uuid.UUID, environment: str) -> None:
    """作用：把当前用户和环境写进事务，供行级安全过滤。
    输入：conn 为事务；owner_id 为用户编号；environment 为环境名。
    输出：无。
    """
    conn.execute(text("SELECT set_config('tripmate.user_id', :user_id, true)"), {"user_id": str(owner_id)})
    conn.execute(text("SELECT set_config('tripmate.environment', :environment, true)"), {"environment": environment})


def request_hash(body: dict) -> str:
    """作用：为请求正文生成稳定指纹，用来判断幂等键是否被换了正文。
    输入：body 为可序列化的字典。
    输出：SHA-256 十六进制字符串。
    """
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def marker_key(secret: str, environment: str, owner_id: uuid.UUID, trip_id: uuid.UUID) -> str:
    """作用：拼出旅行私有标记的 Redis 键，键里不出现用户原文。
    输入：secret 为会话密钥；environment 为环境；owner_id 为用户；trip_id 为旅行。
    输出：缓存键字符串。
    """
    digest = hmac.new(secret.encode(), f"{owner_id}:{trip_id}".encode(), hashlib.sha256).hexdigest()
    return f"tm:v5:{environment}:trip:{digest}"


def private_file(root: Path, environment: str, owner_id: uuid.UUID, trip_id: uuid.UUID) -> Path:
    """作用：算出这条旅行的私有标记文件路径，并确认它落在根目录内。
    输入：root 为私有目录根；environment、owner_id、trip_id 定位文件。
    输出：文件路径。
    """
    path = root / environment / str(owner_id) / f"{trip_id}.txt"
    path.relative_to(root)
    return path


def create_trip(
    engine: Engine,
    owner_id: uuid.UUID,
    environment: str,
    key: str,
    body: dict,
    private_root: Path,
    secret: str,
    redis_client,
    marker: str,
    trip_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """作用：创建一条旅行。同键同正文返回原编号，同键异文拒绝。
    输入：engine 为数据库；owner_id、environment 定位归属；key 为幂等键；body 为正文；private_root、secret、redis_client 用于标记；marker 为私有文件内容；trip_id 可指定编号。
    输出：旅行编号。异文时抛出 409。新键在 Redis 不可用时抛出 503。
    """
    digest = request_hash(body)
    existing = _existing(engine, owner_id, environment, key)
    if existing is not None:
        if existing[1] != digest:
            raise TripError(409, "IDEMPOTENCY_MISMATCH")
        return existing[0]
    if not _redis_available(redis_client):
        raise TripError(503, "DEPENDENCY_UNAVAILABLE", retryable=True)
    trip_id = trip_id or uuid.uuid4()
    try:
        with engine.begin() as conn:
            bind_user(conn, owner_id, environment)
            conn.execute(
                text(
                    """
                    INSERT INTO app.trips (environment, id, owner_id, title, status)
                    VALUES (:environment, :id, :owner_id, :title, 'empty')
                    """
                ),
                {"environment": environment, "id": trip_id, "owner_id": owner_id, "title": body.get("title", "")},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO app.idempotency (environment, id, owner_id, scope, key, request_hash, result_ref)
                    VALUES (:environment, :id, :owner_id, :scope, :key, :request_hash, :result_ref)
                    """
                ),
                {
                    "environment": environment,
                    "id": uuid.uuid4(),
                    "owner_id": owner_id,
                    "scope": SCOPE,
                    "key": key,
                    "request_hash": digest,
                    "result_ref": trip_id,
                },
            )
            conn.execute(
                text(
                    """
                    INSERT INTO app.outbox (environment, id, owner_id, topic, payload)
                    VALUES (:environment, :id, :owner_id, 'trip.created', CAST(:payload AS jsonb))
                    """
                ),
                {
                    "environment": environment,
                    "id": uuid.uuid4(),
                    "owner_id": owner_id,
                    "payload": json.dumps({"trip_id": str(trip_id)}),
                },
            )
    except IntegrityError:
        raced = _existing(engine, owner_id, environment, key)
        if raced is None:
            raise
        if raced[1] != digest:
            raise TripError(409, "IDEMPOTENCY_MISMATCH") from None
        return raced[0]
    path = private_file(private_root, environment, owner_id, trip_id)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.write_text(marker, encoding="utf-8")
    path.chmod(0o600)
    try:
        redis_client.set(marker_key(secret, environment, owner_id, trip_id), marker)
    except RedisError:
        pass
    return trip_id


def _existing(engine: Engine, owner_id: uuid.UUID, environment: str, key: str) -> tuple[uuid.UUID, str] | None:
    """作用：查这个建旅行幂等键以前的结果和指纹。
    输入：engine、owner_id、environment 定位用户；key 为幂等键。
    输出：旅行编号和指纹。没用过时为空。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        row = conn.execute(
            text(
                """
                SELECT result_ref, request_hash FROM app.idempotency
                WHERE scope = :scope AND key = :key
                """
            ),
            {"scope": SCOPE, "key": key},
        ).first()
    if row is None or row[0] is None:
        return None
    return uuid.UUID(str(row[0])), row[1]


def read_trip(engine: Engine, owner_id: uuid.UUID, environment: str, trip_id: uuid.UUID) -> dict | None:
    """作用：读取一条属于当前用户的旅行。
    输入：engine、owner_id、environment 定位用户；trip_id 为旅行编号。
    输出：含编号、标题和状态的字典。看不见时为空。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        row = conn.execute(
            text("SELECT id, title, status FROM app.trips WHERE id = :id AND revoked_at IS NULL"),
            {"id": trip_id},
        ).mappings().first()
    if row is None:
        return None
    return {"trip_id": str(row["id"]), "title": row["title"], "status": row["status"]}


def list_trips(engine: Engine, owner_id: uuid.UUID, environment: str) -> list[dict]:
    """作用：按创建时间列出当前用户在当前环境的旅行。
    输入：engine、owner_id、environment 定位用户。
    输出：旅行字典列表。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, environment)
        rows = conn.execute(
            text(
                """
                SELECT t.id, t.title, t.status, t.created_at,
                       pv.payload->>'city' AS city,
                       pv.payload->'dates' AS dates
                FROM app.trips t
                LEFT JOIN LATERAL (
                  SELECT payload FROM app.plan_versions
                  WHERE environment = t.environment AND trip_id = t.id
                  ORDER BY revision DESC
                  LIMIT 1
                ) pv ON TRUE
                WHERE t.revoked_at IS NULL
                ORDER BY t.created_at
                """
            )
        ).mappings()
        items = []
        for row in rows:
            dates = row["dates"]
            if isinstance(dates, str):
                try:
                    dates = json.loads(dates)
                except ValueError:
                    dates = []
            if not isinstance(dates, list):
                dates = []
            items.append({
                "trip_id": str(row["id"]),
                "title": row["title"],
                "status": row["status"],
                "city": str(row["city"] or ""),
                "dates": [str(item) for item in dates],
                "created_at": row["created_at"].isoformat() if row["created_at"] else "",
            })
        return items


def read_private(root: Path, environment: str, owner_id: uuid.UUID, trip_id: uuid.UUID) -> str | None:
    """作用：读取这条旅行的私有标记文件。
    输入：root、environment、owner_id、trip_id 定位文件。
    输出：文件文本。文件不存在时为空。
    """
    path = private_file(root, environment, owner_id, trip_id)
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def _redis_available(client) -> bool:
    """作用：探测 Redis 是否能响应。
    输入：client 为 Redis 客户端。
    输出：能响应为 True，否则 False。
    """
    try:
        return bool(client.ping())
    except RedisError:
        return False


def login_token(engine: Engine, owner_id: uuid.UUID) -> tuple[str, str]:
    """作用：为登录成功的用户打开一条会话。
    输入：engine 为数据库；owner_id 为用户编号。
    输出：会话原文和 CSRF 原文。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, "login")
        return open_session(conn, owner_id)


def rotate_csrf(engine: Engine, token: str) -> str | None:
    """作用：为仍有效的会话签发新的 CSRF 原文。刷新页面后写操作仍能带上头。
    输入：engine 为数据库；token 为 Cookie 原文。
    输出：新 CSRF。会话无效时为空。
    """
    found = lookup_session(engine, token)
    if found is None:
        return None
    owner_id, _old = found
    csrf = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    csrf_hash = hashlib.sha256(csrf.encode()).hexdigest()
    with engine.begin() as conn:
        bind_user(conn, owner_id, "login")
        updated = conn.execute(
            text(
                """
                UPDATE app.sessions
                SET csrf_hash = :csrf_hash
                WHERE secret_hash = :secret_hash AND revoked_at IS NULL
                """
            ),
            {"csrf_hash": csrf_hash, "secret_hash": digest},
        ).rowcount
    if not updated:
        return None
    return csrf


def logout(engine: Engine, owner_id: uuid.UUID, token: str) -> None:
    """作用：撤销这条会话。
    输入：engine 为数据库；owner_id 为用户；token 为会话原文。
    输出：无。
    """
    with engine.begin() as conn:
        bind_user(conn, owner_id, "login")
        revoke_session(conn, token)


def session_from_cookie(engine: Engine, token: str | None) -> tuple[uuid.UUID, str] | None:
    """作用：从 Cookie 原文找回用户。
    输入：engine 为数据库；token 为 Cookie 值，可空。
    输出：用户编号和 CSRF 哈希。无效时为空。
    """
    if not token:
        return None
    return lookup_session(engine, token)


def require_csrf(csrf_header: str | None, csrf_hash: str) -> None:
    """作用：要求请求头中的 CSRF 与会话一致。
    输入：csrf_header 为请求头，可空；csrf_hash 为库存哈希。
    输出：无。不一致时抛出 403。
    """
    if not csrf_header or not csrf_matches(csrf_header, csrf_hash):
        raise TripError(403, "CSRF")
