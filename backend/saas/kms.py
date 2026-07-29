"""API Key KMS:Fernet 对称加密(信封加密模式)。

主密钥来自 Settings.MASTER_ENCRYPTION_KEY(留空时开发环境派生)。
所有交易所凭证在落库前必须加密,日志与响应中只允许出现脱敏值。
"""

from __future__ import annotations

from cryptography.fernet import Fernet

from common.config import settings

# 模块级 Fernet 实例(导入时构造一次)
_fernet = Fernet(settings.fernet_key)


def encrypt_api_key(
    key: str,
    secret: str,
    passphrase: str | None,
) -> tuple[str, str, str | None]:
    """加密 key/secret/passphrase 三个字段。

    返回 (加密key, 加密secret, 加密passphrase),passphrase 为 None 时返回 None。
    """
    enc_key = _fernet.encrypt(key.encode("utf-8")).decode("ascii")
    enc_secret = _fernet.encrypt(secret.encode("utf-8")).decode("ascii")
    enc_passphrase: str | None = None
    if passphrase:
        enc_passphrase = _fernet.encrypt(passphrase.encode("utf-8")).decode("ascii")
    return enc_key, enc_secret, enc_passphrase


def decrypt_api_key(
    encrypted_key: str,
    encrypted_secret: str,
    encrypted_passphrase: str | None,
) -> tuple[str, str, str | None]:
    """解密返回明文三元组(仅执行 worker 内部调用,不得外泄)。"""
    key = _fernet.decrypt(encrypted_key.encode("ascii")).decode("utf-8")
    secret = _fernet.decrypt(encrypted_secret.encode("ascii")).decode("utf-8")
    passphrase: str | None = None
    if encrypted_passphrase:
        passphrase = _fernet.decrypt(encrypted_passphrase.encode("ascii")).decode("utf-8")
    return key, secret, passphrase


def mask_api_key(key: str) -> str:
    """脱敏显示:保留首尾少量字符,用于日志与列表响应。

    例:`abcdefghijk` -> `abc...ijk`;过短则返回 `***`。
    """
    if len(key) <= 8:
        return "***"
    return f"{key[:3]}...{key[-3:]}"


# ---------------- 通用字段加解密(通知渠道配置等)----------------
# Fernet 密文以 "gAAAAA" 开头,据此判断是否已加密避免重复加密。
_FERNET_PREFIX = "gAAAAA"


def encrypt_value(plaintext: str) -> str:
    """加密单个字符串字段,返回 Fernet 密文(ascii str)。

    空串原样返回(不加密空值);已是密文则原样返回(幂等)。
    """
    if not plaintext:
        return plaintext
    if plaintext.startswith(_FERNET_PREFIX):
        return plaintext
    return _fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_value(ciphertext: str) -> str:
    """解密单个字符串字段,返回明文。

    解密失败(非密文 / 密钥不符)时原样返回,保证未加密的旧数据可读。
    """
    if not ciphertext or not ciphertext.startswith(_FERNET_PREFIX):
        return ciphertext
    try:
        return _fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except Exception:  # noqa: BLE001 - 解密失败按明文兜底
        return ciphertext


def mask_value(value: str) -> str:
    """脱敏显示通用版:用于通知配置响应中隐藏敏感字段。

    过短返回 "***",否则保留首尾各 3 字符。
    """
    if not value or len(value) <= 8:
        return "***"
    return f"{value[:3]}...{value[-3:]}"
