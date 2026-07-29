"""密码哈希、JWT 签发/校验、OAuth2 依赖。

- 密码:passlib bcrypt
- JWT:python-jose,HS256,access + refresh 双 token
- H7(2026-07-26):jti + Redis 黑名单支持登出 / 改密撤销 token
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from passlib.context import CryptContext

from common.config import settings

logger = logging.getLogger(__name__)

# 密码哈希上下文
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# OAuth2 Bearer 依赖(tokenUrl 仅用于 OpenAPI 文档展示)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

TOKEN_TYPE_ACCESS: Literal["access"] = "access"
TOKEN_TYPE_REFRESH: Literal["refresh"] = "refresh"

# H7:Redis 黑名单 key 前缀
# - jti 黑名单:auth:blacklist:jti:{jti} → "1",TTL = token 剩余有效期
# - 用户级撤销:auth:revoked_before:{user_id} → epoch 秒,TTL = refresh token 最大有效期
#   改密 / 重置密码时设置,所有 iat < 该时间戳的 token 立即失效
_JTI_BLACKLIST_PREFIX = "auth:blacklist:jti:"
_USER_REVOKED_BEFORE_PREFIX = "auth:revoked_before:"


class TokenError(Exception):
    """JWT 无效或类型不符。"""


def hash_password(password: str) -> str:
    """生成 bcrypt 哈希。"""
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    """校验明文密码与哈希。"""
    return pwd_context.verify(plain, hashed)


def _create_token(
    subject: str,
    tenant_id: uuid.UUID,
    token_type: Literal["access", "refresh"],
    extra: dict[str, Any] | None = None,
) -> str:
    """构造并签发 JWT。"""
    now = datetime.now(timezone.utc)
    if token_type == TOKEN_TYPE_ACCESS:
        expire = now + timedelta(minutes=settings.access_token_expire_minutes)
    else:
        expire = now + timedelta(days=settings.refresh_token_expire_days)

    payload: dict[str, Any] = {
        "sub": subject,
        "tid": str(tenant_id),
        "type": token_type,
        "iat": now,
        "exp": expire,
        # H7:JWT 唯一 ID,用于登出时撤销单个 token
        "jti": uuid.uuid4().hex,
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)


def create_access_token(user_id: uuid.UUID, tenant_id: uuid.UUID, role: str) -> str:
    """签发 access token(携带 role)。"""
    return _create_token(
        str(user_id),
        tenant_id,
        TOKEN_TYPE_ACCESS,
        extra={"role": role},
    )


def create_refresh_token(user_id: uuid.UUID, tenant_id: uuid.UUID) -> str:
    """签发 refresh token(仅用于换取新 access token)。"""
    return _create_token(str(user_id), tenant_id, TOKEN_TYPE_REFRESH)


def decode_token(token: str) -> dict[str, Any]:
    """解码并校验签名/过期,失败抛 TokenError。

    H7:仅校验签名与过期,**不**校验 jti 黑名单(避免每次请求都查 Redis)。
    黑名单校验由 ``is_token_revoked`` 在鉴权依赖中显式调用,使无状态 JWT
    的快速路径不受 Redis 故障影响(Redis 不可用时降级放行)。
    """
    try:
        return jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
    except JWTError as exc:
        raise TokenError(str(exc)) from exc


# ---- H7:token 撤销(登出 / 改密) ----


async def revoke_token_jti(jti: str, exp: int) -> None:
    """将单个 token 的 jti 加入 Redis 黑名单,TTL = token 剩余有效期。

    Redis 不可用时降级跳过(记录 warning),不阻断登出流程 ——
    token 仍会在自然过期后失效,仅无法立即撤销。
    """
    if not jti:
        return
    now = int(datetime.now(timezone.utc).timestamp())
    ttl = max(int(exp) - now, 1)
    try:
        from common.redis_client import get_redis

        await get_redis().set(f"{_JTI_BLACKLIST_PREFIX}{jti}", "1", ex=ttl)
    except Exception as exc:  # noqa: BLE001 - Redis 故障降级
        logger.warning("撤销 jti=%s 写入 Redis 失败(降级跳过): %s", jti, exc)


async def revoke_all_user_tokens(user_id: str) -> None:
    """撤销某用户全部已签发 token(改密 / 重置密码时调用)。

    在 Redis 记录 ``auth:revoked_before:{user_id}`` = 当前时间戳,
    所有 ``iat < revoked_before`` 的 token 立即失效。
    TTL = refresh token 最大有效期(过期后旧 token 自然失效,无需保留标记)。
    """
    now = int(datetime.now(timezone.utc).timestamp())
    ttl = settings.refresh_token_expire_days * 86400
    try:
        from common.redis_client import get_redis

        await get_redis().set(
            f"{_USER_REVOKED_BEFORE_PREFIX}{user_id}", now, ex=ttl
        )
    except Exception as exc:  # noqa: BLE001 - Redis 故障降级
        logger.warning("撤销用户 %s 全部 token 写入 Redis 失败(降级跳过): %s", user_id, exc)


async def is_token_revoked(payload: dict[str, Any]) -> bool:
    """检查 token 是否已被撤销(jti 黑名单或用户级撤销)。

    H7:在 ``get_current_user`` 鉴权依赖中调用。Redis 不可用时降级放行
    (返回 False),避免 Redis 故障导致全员无法登录。

    Args:
        payload: ``decode_token`` 返回的 JWT payload。

    Returns:
        True 表示已撤销(应拒绝);False 表示有效。
    """
    jti = payload.get("jti")
    user_id = payload.get("sub")
    iat = payload.get("iat")
    if not user_id or not iat:
        return False
    try:
        from common.redis_client import get_redis

        redis = get_redis()
        # 1. jti 黑名单(登出单 token)
        if jti:
            if await redis.exists(f"{_JTI_BLACKLIST_PREFIX}{jti}"):
                return True
        # 2. 用户级撤销(改密 / 重置密码,iat < revoked_before)
        revoked_before = await redis.get(f"{_USER_REVOKED_BEFORE_PREFIX}{user_id}")
        if revoked_before and int(iat) < int(revoked_before):
            return True
    except Exception as exc:  # noqa: BLE001 - Redis 故障降级放行
        logger.warning("检查 token 撤销状态失败(降级放行): %s", exc)
        return False
    return False
