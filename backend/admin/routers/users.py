"""用户管理路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。

包含用户 CRUD 与真实盘授权(QF-RTA-1)端点。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.db import get_db
from common.models import Role, Tenant, User
from common.rls import bypass_rls

from ._shared import (
    RealTradingAuthStatus,
    RealTradingAuthTogglePayload,
    UserAdminRead,
    UserUpdatePayload,
    _enum_val,
    _get_effective_real_trading_system,
    _write_admin_audit,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/users")
async def list_users(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    search: str | None = Query(None, description="按邮箱搜索"),
    # M10:排序字段白名单,防 getattr 任意列。
    sort: Literal["created_at", "email", "name", "role", "is_active"] = Query("created_at"),
    order: Literal["asc", "desc"] = Query("desc"),
    filter: str | None = Query(None, description="按 role 筛选"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """用户列表(跨租户,分页 / 搜索 / 筛选)。"""
    await bypass_rls(session)

    stmt = select(User)
    if search:
        stmt = stmt.where(User.email.ilike(f"%{search}%"))
    if filter:
        try:
            role_filter = Role(filter)
            stmt = stmt.where(User.role == role_filter)
        except ValueError:
            pass

    sort_col = getattr(User, sort, User.created_at)
    stmt = stmt.order_by(sort_col.desc() if order == "desc" else sort_col.asc())

    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await session.execute(
        stmt.offset((page - 1) * page_size).limit(page_size)
    )
    users = rows.scalars().all()

    # 批量查询租户名
    tenant_ids = {u.tenant_id for u in users}
    tenant_map: dict[uuid.UUID, str] = {}
    if tenant_ids:
        t_rows = await session.execute(
            select(Tenant).where(Tenant.id.in_(tenant_ids))
        )
        tenant_map = {t.id: t.name for t in t_rows.scalars().all()}

    items = [
        UserAdminRead(
            id=str(u.id),
            tenant_id=str(u.tenant_id),
            email=u.email,
            role=_enum_val(u.role),
            is_active=u.is_active,
            created_at=u.created_at.isoformat() if u.created_at else "",
            tenant_name=tenant_map.get(u.tenant_id, ""),
            language=u.language,
            real_trading_authorized=bool(getattr(u, "real_trading_authorized", False)),
        )
        for u in users
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.put("/users/{user_id}")
async def update_user(
    user_id: uuid.UUID,
    payload: UserUpdatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> UserAdminRead:
    """编辑用户(角色 / 状态)。"""
    await bypass_rls(session)
    row = await session.execute(select(User).where(User.id == user_id))
    user = row.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")

    changes: dict[str, Any] = {}
    if payload.role is not None:
        user.role = payload.role
        changes["role"] = payload.role.value
    if payload.is_active is not None:
        user.is_active = payload.is_active
        changes["is_active"] = payload.is_active
    # QF-RTA-1(2026-07-26):真实盘授权字段更新
    # 系统级开关为 False 时,管理员即使设为 True 也仅记录但实际执行时会被拦截;
    # 但允许字段写入(便于系统开关打开后立即生效),仅 warning 提示。
    if payload.real_trading_authorized is not None:
        from common.config import settings

        old_val = bool(getattr(user, "real_trading_authorized", False))
        new_val = bool(payload.real_trading_authorized)
        if old_val != new_val:
            user.real_trading_authorized = new_val  # type: ignore[assignment]
            changes["real_trading_authorized"] = {"from": old_val, "to": new_val}
            if new_val and not settings.real_trading_authorized_system:
                logger.warning(
                    "[rta] 管理员已开启用户 %s 的真实盘授权,但系统级总开关 "
                    "REAL_TRADING_AUTHORIZED_SYSTEM=false,实际下单仍会被拦截;"
                    "请由 super_admin 在系统配置页开启系统开关后生效。",
                    user.email,
                )

    await _write_admin_audit(
        session,
        admin_user=admin,
        action="user.update",
        resource_type="user",
        resource_id=str(user_id),
        detail=changes,
        request=request,
    )
    await session.commit()
    await session.refresh(user)

    t_row = await session.execute(
        select(Tenant).where(Tenant.id == user.tenant_id)
    )
    t = t_row.scalar_one_or_none()
    return UserAdminRead(
        id=str(user.id),
        tenant_id=str(user.tenant_id),
        email=user.email,
        role=_enum_val(user.role),
        is_active=user.is_active,
        created_at=user.created_at.isoformat() if user.created_at else "",
        tenant_name=t.name if t else "",
        language=user.language,
        real_trading_authorized=bool(getattr(user, "real_trading_authorized", False)),
    )


# ---------------- 真实盘授权管理(QF-RTA-1,2026-07-26) ----------------


@router.get("/real-trading-authorization", response_model=RealTradingAuthStatus)
async def get_real_trading_authorization(
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> RealTradingAuthStatus:
    """查询真实盘授权状态(系统级 + 当前管理员)。

    任何 admin 角色均可查看(便于自身了解是否已授权);
    切换系统级开关需 super_admin 权限(下方 PUT 端点)。
    """
    effective, source = _get_effective_real_trading_system()
    current_user_auth = bool(getattr(admin, "real_trading_authorized", False))
    summary = (
        f"系统级开关={'开启' if effective else '关闭'}"
        f"(来源={source});当前用户 {admin.email} 真实盘授权={'已开启' if current_user_auth else '未开启'};"
    )
    if effective and current_user_auth:
        summary += " 真实盘下单已放行。"
    elif effective and not current_user_auth:
        summary += " 系统已开但用户未授权,真实盘下单将被拦截。"
    else:
        summary += " 系统总开关未开,所有真实盘下单被拦截。"
    return RealTradingAuthStatus(
        system_authorized=effective,
        system_authorized_source=source,
        current_user_authorized=current_user_auth,
        current_user_email=admin.email,
        summary_zh=summary,
    )


@router.put("/real-trading-authorization", response_model=RealTradingAuthStatus)
async def toggle_real_trading_authorization(
    payload: RealTradingAuthTogglePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> RealTradingAuthStatus:
    """切换系统级真实盘授权总开关(仅 super_admin)。

    - 运行时覆盖,不修改 .env 文件,重启后回退到 .env 配置;
    - 若要永久生效,需在 .env 中设置 REAL_TRADING_AUTHORIZED_SYSTEM=true;
    - 切换操作记审计日志 + critical 告警(防误操作)。
    """
    from common.config import set_real_trading_system_runtime_override

    if admin.role != Role.super_admin:
        raise HTTPException(
            status_code=403,
            detail="仅 super_admin 可切换系统级真实盘授权开关",
        )

    old_effective, _ = _get_effective_real_trading_system()
    new_val = bool(payload.system_authorized)
    set_real_trading_system_runtime_override(new_val)

    await _write_admin_audit(
        session,
        admin_user=admin,
        action="admin.real_trading.toggle",
        resource_type="system",
        resource_id="real_trading_authorization",
        detail={
            "old_effective": old_effective,
            "new_value": new_val,
            "source": "runtime_override",
        },
        request=request,
    )
    await session.commit()

    logger.warning(
        "[rta] super_admin %s 切换系统级真实盘授权总开关:%s -> %s(运行时覆盖,.env 未变,重启后回退)",
        admin.email, old_effective, new_val,
    )
    # 重新查询以返回最新状态
    return await get_real_trading_authorization(admin=admin, session=session)


@router.post(
    "/users/{user_id}/real-trading-authorize",
    response_model=UserAdminRead,
)
async def set_user_real_trading_authorization(
    user_id: uuid.UUID,
    payload: RealTradingAuthTogglePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> UserAdminRead:
    """单用户真实盘授权切换(admin 可调;super_admin 可关任何用户)。

    - 普通管理员(tenant_admin)只能切换本租户用户;
    - super_admin 可跨租户切换任意用户;
    - 系统级开关为 False 时,用户字段即使为 True 也无法实际下单
      (双重保护,见 ExecutionOrchestrator._check_real_trading_authorized)。
    """
    await bypass_rls(session)
    row = await session.execute(select(User).where(User.id == user_id))
    user = row.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")

    # tenant_admin 仅可操作本租户用户(super_admin 跨租户)
    if admin.role != Role.super_admin and user.tenant_id != admin.tenant_id:
        raise HTTPException(
            status_code=403,
            detail="仅可操作本租户用户(super_admin 可跨租户)",
        )

    old_val = bool(getattr(user, "real_trading_authorized", False))
    new_val = bool(payload.system_authorized)
    user.real_trading_authorized = new_val  # type: ignore[assignment]

    await _write_admin_audit(
        session,
        admin_user=admin,
        action="user.real_trading_authorize",
        resource_type="user",
        resource_id=str(user_id),
        detail={
            "user_email": user.email,
            "old_value": old_val,
            "new_value": new_val,
        },
        request=request,
    )
    await session.commit()
    await session.refresh(user)

    t_row = await session.execute(
        select(Tenant).where(Tenant.id == user.tenant_id)
    )
    t = t_row.scalar_one_or_none()
    logger.warning(
        "[rta] admin %s 切换用户 %s 真实盘授权:%s -> %s",
        admin.email, user.email, old_val, new_val,
    )
    return UserAdminRead(
        id=str(user.id),
        tenant_id=str(user.tenant_id),
        email=user.email,
        role=_enum_val(user.role),
        is_active=user.is_active,
        created_at=user.created_at.isoformat() if user.created_at else "",
        tenant_name=t.name if t else "",
        language=user.language,
        real_trading_authorized=bool(getattr(user, "real_trading_authorized", False)),
    )
