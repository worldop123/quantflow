"""后台管理端鉴权依赖。

- ``is_system_admin(user)``:判断用户是否为系统管理员(Role.super_admin)
- ``require_admin``:FastAPI 依赖,要求当前用户为系统管理员,否则 403
- ``require_admin_or_developer``:FastAPI 依赖,允许 super_admin 或 developer 角色访问(ASO-3.1)

系统管理员区别于租户管理员(tenant_admin):系统管理员可跨租户访问全部数据,
路由中通过 ``bypass_rls`` 关闭行级安全以查询跨租户记录。

developer 角色边界(ASO-3.1):
- 可访问:插件上传/审核/配置只读、策略调试、审计日志只读、系统配置只读;
- 不可访问:租户/用户管理、全局配置写入、其他管理端写操作。
- 因此 ``require_admin_or_developer`` 仅用于"开发者可参与但管理员监督"的端点
  (如插件上传 / 插件审核只读列表);其余写操作仍走 ``require_admin``。

H10(2026-07-26):移除 admin_emails 邮箱白名单提权分支。原有白名单允许任意
邮箱命中 ``settings.admin_emails`` 的用户直接获 super_admin 权限,绕过 Role 校验。
现所有管理员已通过 bootstrap 迁移为 Role.super_admin,白名单分支废弃删除。
``settings.admin_emails`` 仅保留作为 bootstrap 初始管理员分配依据,不再参与运行时鉴权。
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_db
from common.models import Role, User
from common.rls import bypass_rls
from saas.dependencies import get_current_user


def is_system_admin(user: User) -> bool:
    """判断用户是否为系统管理员(仅 Role.super_admin)。

    H10:已移除 admin_emails 邮箱白名单分支(原分支可绕过 Role 校验提权)。
    管理员必须通过 Role.super_admin 显式授权,不再支持邮箱白名单运行时提权。
    """
    return user.role == Role.super_admin


async def require_admin(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> User:
    """要求当前用户为系统管理员,否则 403。

    同时关闭当前事务的行级安全,使后续跨租户查询不受 RLS 约束。
    ``bypass_rls`` 使用 SET LOCAL,事务结束自动复位,不影响其他请求。
    """
    if not is_system_admin(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="需要系统管理员权限",
        )
    # 关闭 RLS,允许跨租户查询(admin 全局视角)
    await bypass_rls(session)
    return user


async def require_admin_or_developer(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> User:
    """要求当前用户为系统管理员或开发者角色,否则 403(ASO-3.1)。

    使用场景:插件上传 / 插件审核只读列表 / 审计日志只读 / 系统配置只读 等端点。
    developer 角色可参与协作但无管理权;super_admin 拥有全部权限。

    注意:``bypass_rls`` 仅对 super_admin 调用,developer 仍在 RLS 约束下
    仅可见本租户数据(防止开发者越权跨租户读取)。
    """
    if is_system_admin(user):
        # super_admin 关闭 RLS 跨租户查询
        await bypass_rls(session)
        return user
    if user.role == Role.developer:
        # developer 不 bypass RLS,仅可见本租户
        return user
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="需要系统管理员或开发者权限",
    )


__all__ = ["is_system_admin", "require_admin", "require_admin_or_developer"]
