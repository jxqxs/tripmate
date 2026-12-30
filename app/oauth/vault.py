"""用本地保管密钥加密 OAuth 客户端密钥和用户令牌。"""
import json  # 明文先收成 JSON 再加密

from cryptography.fernet import Fernet, InvalidToken  # 对称加密，密钥格式固定

from app.services.trips import TripError  # 密钥错误时明确失败，不改存明文


def fernet_from_key(raw: str) -> Fernet:
    """作用：按 Fernet 格式构造加密器。
    输入：raw 为 TM_OAUTH_VAULT_KEY 原文。
    输出：Fernet。格式不对时抛出 Check 之外的业务错误。
    """
    try:
        return Fernet(raw.encode())  # Fernet 要求 32 字节 urlsafe base64
    except Exception as exc:
        raise TripError(503, "VAULT_KEY") from exc  # 不回显密钥内容


def seal(raw_key: str, payload: dict) -> str:
    """作用：把字典加密成可入库的密文。
    输入：raw_key 为保管密钥；payload 为待保护对象。
    输出：密文字符串。
    """
    token = fernet_from_key(raw_key).encrypt(json.dumps(payload, ensure_ascii=False).encode())  # 先序列化再加密
    return token.decode()  # 数据库按文本保存


def unseal(raw_key: str, cipher: str) -> dict:
    """作用：解开密文。密钥错误或密文损坏时失败。
    输入：raw_key 为保管密钥；cipher 为库存密文。
    输出：原来的字典。失败时抛出 VAULT_CORRUPT。
    """
    try:
        plain = fernet_from_key(raw_key).decrypt(cipher.encode())  # 密钥不对会失败
    except (InvalidToken, TripError) as exc:
        raise TripError(503, "VAULT_CORRUPT") from exc  # 不降级为明文
    data = json.loads(plain.decode())  # 还原对象
    if not isinstance(data, dict):
        raise TripError(503, "VAULT_CORRUPT")  # 结构不对也视为损坏
    return data  # 只在进程内使用
