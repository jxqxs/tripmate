"""保存应用级客户端注册和用户级令牌。明文只在解密后的进程内出现。"""
import uuid  # 连接编号
from datetime import datetime, timezone  # 写入时间

from sqlalchemy import text  # 读写注册和令牌

from app.oauth.vault import seal, unseal  # 加解密
from app.services.trips import TripError, bind_user  # 行级安全和错误


def load_client(runtime) -> dict | None:
    """作用：读取当前环境已保存的客户端注册。
    输入：runtime 含数据库、环境和保管密钥。
    输出：client_info。没有时为空。密文损坏时抛错。
    """
    redirect = getattr(runtime, "tuniu_redirect", "")  # 回调地址参与绑定
    with runtime.engine.begin() as conn:
        row = conn.execute(
            text(
                """
                SELECT payload_cipher FROM app.oauth_clients
                -- 同一环境、签发方和回调只复用一份注册
                WHERE environment = :environment AND issuer = :issuer AND redirect_uri = :redirect
                """
            ),
            {"environment": runtime.environment, "issuer": "https://openapi.tuniu.cn", "redirect": redirect},
        ).first()
    if row is None:
        return None  # 尚未注册
    return unseal(runtime.oauth_vault_key, row[0])  # 解开后才得到 client_id


def save_client(runtime, info: dict) -> None:
    """作用：加密保存客户端注册。并发时保留先写入的一份。
    输入：runtime 为运行期；info 含 client_id、认证方式和可选密钥。
    输出：无。
    """
    cipher = seal(runtime.oauth_vault_key, info)  # 客户端密钥也进密文
    secret_cipher = seal(runtime.oauth_vault_key, {"client_secret": info["client_secret"]}) if info.get("client_secret") else None  # 没有密钥就空着
    with runtime.engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO app.oauth_clients (
                  environment, issuer, redirect_uri, client_id, auth_method, secret_cipher, expires_at, payload_cipher
                )
                -- 并发首次注册时保留先写入的客户端
                VALUES (
                  :environment, :issuer, :redirect, :client_id, :auth_method, :secret_cipher, :expires_at, :payload
                )
                ON CONFLICT (environment, issuer, redirect_uri) DO NOTHING
                """
            ),
            {
                "environment": runtime.environment,
                "issuer": info["issuer"],
                "redirect": info["redirect_uri"],
                "client_id": info["client_id"],
                "auth_method": info["auth_method"],
                "secret_cipher": secret_cipher,
                "expires_at": info.get("expires_at"),
                "payload": cipher,
            },
        )


def load_tokens(runtime, owner_id: uuid.UUID, resource: str) -> dict | None:
    """作用：读取当前用户在某个资源上的令牌。
    输入：runtime、owner_id、resource。
    输出：令牌字典。没有或连接已撤销时为空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只能读自己的令牌
        row = conn.execute(
            text(
                """
                SELECT t.token_cipher, t.expires_at, t.connection_id, c.status
                FROM app.oauth_tokens t
                -- 连接必须仍有效
                JOIN app.tool_connections c
                  ON c.environment = t.environment AND c.id = t.connection_id
                WHERE t.environment = :environment AND t.owner_id = :owner AND t.resource = :resource
                """
            ),
            {"environment": runtime.environment, "owner": owner_id, "resource": resource},
        ).mappings().first()
    if row is None or row["status"] != "connected":
        return None  # 未连接或已断开
    payload = unseal(runtime.oauth_vault_key, row["token_cipher"])  # 解开令牌包
    payload["connection_id"] = str(row["connection_id"])  # 供刷新和断开使用
    payload["expires_at"] = row["expires_at"].isoformat() if row["expires_at"] else None  # 到期时间
    return payload  # 只在进程内使用


def save_tokens(runtime, owner_id: uuid.UUID, resource: str, issuer: str, scopes: str, tokens: dict, connection_id: uuid.UUID) -> None:
    """作用：加密保存或轮换用户令牌，并把连接标成已连接。
    输入：runtime、owner_id、resource、issuer、scopes、tokens、connection_id。
    输出：无。
    """
    cipher = seal(runtime.oauth_vault_key, tokens)  # 访问令牌和刷新令牌一起加密
    expires = tokens.get("expires_at")  # 可空
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只写自己的行
        conn.execute(
            text(
                """
                INSERT INTO app.tool_connections (
                  environment, id, owner_id, provider, status, resource, issuer, scopes
                )
                -- 同一连接编号重复授权时恢复为已连接
                VALUES (
                  :environment, :id, :owner, :provider, 'connected', :resource, :issuer, :scopes
                )
                ON CONFLICT (environment, id) DO UPDATE
                SET status = 'connected', revoked_at = NULL, resource = :resource, issuer = :issuer, scopes = :scopes
                """
            ),
            {
                "environment": runtime.environment,
                "id": connection_id,
                "owner": owner_id,
                "provider": "tuniu_train" if resource.endswith("/train") else "tuniu_hotel",
                "resource": resource,
                "issuer": issuer,
                "scopes": scopes,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.oauth_tokens (
                  environment, owner_id, resource, connection_id, issuer, scopes, token_cipher, expires_at, updated_at
                )
                -- 刷新或重新授权时整包替换，避免新旧刷新令牌并存
                VALUES (
                  :environment, :owner, :resource, :connection_id, :issuer, :scopes, :cipher, :expires_at, :updated
                )
                ON CONFLICT (environment, owner_id, resource) DO UPDATE
                SET connection_id = :connection_id, issuer = :issuer, scopes = :scopes,
                    token_cipher = :cipher, expires_at = :expires_at, updated_at = :updated
                """
            ),
            {
                "environment": runtime.environment,
                "owner": owner_id,
                "resource": resource,
                "connection_id": connection_id,
                "issuer": issuer,
                "scopes": scopes,
                "cipher": cipher,
                "expires_at": expires,
                "updated": datetime.now(timezone.utc),
            },
        )


def list_connections(runtime, owner_id: uuid.UUID) -> list[dict]:
    """作用：列出当前用户的途牛连接，不含令牌。
    输入：runtime 和 owner_id。
    输出：连接状态列表。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只看自己的连接
        rows = conn.execute(
            text(
                """
                SELECT id, provider, status, resource, scopes, created_at, revoked_at
                FROM app.tool_connections
                -- 当前环境和当前账号
                WHERE environment = :environment AND owner_id = :owner
                ORDER BY created_at
                """
            ),
            {"environment": runtime.environment, "owner": owner_id},
        ).mappings().all()
    items = []  # 对外列表
    for row in rows:
        resource_name = "train" if str(row["resource"] or "").endswith("/train") else "hotel"  # 给前端稳定别名
        items.append({
            "id": str(row["id"]),
            "provider": row["provider"],
            "status": row["status"],
            "resource": row["resource"],
            "resource_name": resource_name,
            "scopes": row["scopes"],
        })  # 不返回密文和令牌
    return items  # 给状态接口使用


def revoke_local(runtime, owner_id: uuid.UUID, connection_id: uuid.UUID) -> dict | None:
    """作用：先在本地冻结连接并删除令牌。
    输入：runtime、owner_id、connection_id。
    输出：被撤销的资源信息。不存在时为空。
    """
    with runtime.engine.begin() as conn:
        bind_user(conn, owner_id, runtime.environment)  # 只能撤自己的连接
        row = conn.execute(
            text(
                """
                SELECT id, resource, status FROM app.tool_connections
                -- 先确认归属
                WHERE environment = :environment AND id = :id
                """
            ),
            {"environment": runtime.environment, "id": connection_id},
        ).mappings().first()
        if row is None:
            return None  # 别人的连接表现为不存在
        conn.execute(
            text(
                """
                UPDATE app.tool_connections
                -- 本地立即不可用
                SET status = 'revoked', revoked_at = :moment
                WHERE environment = :environment AND id = :id
                """
            ),
            {"environment": runtime.environment, "id": connection_id, "moment": datetime.now(timezone.utc)},
        )
        conn.execute(
            text(
                """
                DELETE FROM app.oauth_tokens
                -- 断开后本地不再持有可用令牌
                WHERE environment = :environment AND owner_id = :owner AND connection_id = :id
                """
            ),
            {"environment": runtime.environment, "owner": owner_id, "id": connection_id},
        )
    return {"id": str(connection_id), "resource": row["resource"], "status": "revoked"}  # 只返回状态
