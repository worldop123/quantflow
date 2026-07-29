"""FastAPI 依赖注入:当前用户、租户上下文、RBAC 角色校验。

- get_current_user:解析 access token,设置 RLS 租户上下文,返回 User
- get_current_tenant:在 get_current_user 基础上重申租户上下文(供路由依赖)
- require_role(*roles):RBAC 装饰器式工厂,要求当前用户角色命中其一
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

from fastapi import Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_db
from common.models import Role, User
from common.rls import set_tenant_id
from common.security import (
    TOKEN_TYPE_ACCESS,
    TokenError,
    decode_token,
    is_token_revoked,
    oauth2_scheme,
)
from saas.auth_service import get_user_by_id


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    session: AsyncSession = Depends(get_db),
) -> User:
    """解析 access token,从 tid 设置 RLS 上下文,返回当前 User。

    401:token 无效/非 access/用户不存在或禁用/已撤销(H7)。
    """
    credentials_exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="无法验证凭据",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_token(token)
    except TokenError:
        raise credentials_exc

    if payload.get("type") != TOKEN_TYPE_ACCESS:
        raise credentials_exc

    user_id_raw = payload.get("sub")
    tenant_id_raw = payload.get("tid")
    if not user_id_raw or not tenant_id_raw:
        raise credentials_exc

    try:
        user_id = uuid.UUID(str(user_id_raw))
        tenant_id = uuid.UUID(str(tenant_id_raw))
    except ValueError:
        raise credentials_exc

    # H7:检查 token 是否已被撤销(登出 / 改密)。Redis 不可用时降级放行。
    if await is_token_revoked(payload):
        raise credentials_exc

    # 从可信 JWT 的 tid 设置租户上下文,使后续查询在 RLS 约束下进行
    await set_tenant_id(session, tenant_id)
    user = await get_user_by_id(session, user_id)
    if user is None or not user.is_active:
        raise credentials_exc
    return user


async def get_current_tenant(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> User:
    """返回当前用户,并(幂等)确保 DB 会话已设置 tenant_id 供 RLS 使用。

    路由凡需访问租户隔离数据,应 Depends(get_current_tenant)。
    """
    await set_tenant_id(session, user.tenant_id)
    return user


def require_role(*roles: Role) -> Callable[..., object]:
    """RBAC 工厂:要求当前用户角色在 roles 内,否则 403。

    用法:`user: User = Depends(require_role(Role.tenant_admin, Role.risk))`

    super_admin 为系统级超管,拥有全部端点访问权限,自动放行(无需在各端点显式列举),
    避免新增端点时漏列 super_admin 导致超管被 403 拒绝。

    developer 角色读权限继承(2026-07-28,3role-e2e S-5):端点凡对 viewer 开放,
    developer 自动放行。developer 是插件开发者,需查看行情/持仓/回测等只读数据
    支撑调试工作;此前 ~80 个端点逐一漏列 developer 导致其几乎所有页面 403。
    写操作端点(未含 viewer)不受影响,仍按显式列表拦截。
    """

    async def _checker(user: User = Depends(get_current_tenant)) -> User:
        if user.role == Role.super_admin:
            return user
        if user.role == Role.developer and Role.viewer in roles:
            return user
        if user.role not in roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="权限不足")
        return user

    return _checker
