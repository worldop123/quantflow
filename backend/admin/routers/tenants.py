"""租户管理路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.audit_decorator import audited, set_audit_detail
from common.db import get_db
from common.models import Plan, Subscription, Tenant, User
from common.rls import bypass_rls

from ._shared import (
    TenantAdminRead,
    TenantUpdatePayload,
    _build_tenant_read,
    _require_confirm,
    _write_admin_audit,
)

router = APIRouter()


@router.get("/tenants")
async def list_tenants(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    search: str | None = Query(None, description="按名称 / slug 搜索"),
    # M10(2026-07-26):排序字段限定白名单,防止 getattr 任意列触发意外属性访问。
    sort: Literal["created_at", "name", "slug", "plan"] = Query(
        "created_at", description="排序字段(created_at / name / slug / plan)"
    ),
    order: Literal["asc", "desc"] = Query("desc", description="asc / desc"),
    filter: str | None = Query(None, description="按 plan 或 status 筛选"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """租户列表(分页 / 搜索 / 筛选)。"""
    await bypass_rls(session)

    stmt = select(Tenant)
    if search:
        pattern = f"%{search}%"
        stmt = stmt.where(or_(Tenant.name.ilike(pattern), Tenant.slug.ilike(pattern)))
    if filter:
        try:
            plan_filter = Plan(filter)
            stmt = stmt.where(Tenant.plan == plan_filter)
        except ValueError:
            pass  # 非法 filter 忽略

    # 排序
    sort_col = getattr(Tenant, sort, Tenant.created_at)
    stmt = stmt.order_by(sort_col.desc() if order == "desc" else sort_col.asc())

    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await session.execute(
        stmt.offset((page - 1) * page_size).limit(page_size)
    )
    tenants = rows.scalars().all()
    items = [await _build_tenant_read(session, t) for t in tenants]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.put("/tenants/{tenant_id}")
async def update_tenant(
    tenant_id: uuid.UUID,
    payload: TenantUpdatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> TenantAdminRead:
    """编辑租户(修改订阅 / 配额 / 状态)。"""
    await bypass_rls(session)
    row = await session.execute(select(Tenant).where(Tenant.id == tenant_id))
    tenant = row.scalar_one_or_none()
    if tenant is None:
        raise HTTPException(status_code=404, detail="租户不存在")

    changes: dict[str, Any] = {}
    if payload.name is not None:
        tenant.name = payload.name
        changes["name"] = payload.name
    if payload.plan is not None:
        tenant.plan = payload.plan
        changes["plan"] = payload.plan.value

    # 更新订阅配额
    sub_row = await session.execute(
        select(Subscription)
        .where(Subscription.tenant_id == tenant.id)
        .order_by(Subscription.period_end.desc())
        .limit(1)
    )
    sub = sub_row.scalar_one_or_none()
    if sub is not None:
        if payload.max_traders is not None:
            sub.max_traders = payload.max_traders
            changes["max_traders"] = payload.max_traders
        if payload.max_llm_calls_month is not None:
            sub.max_llm_calls_month = payload.max_llm_calls_month
            changes["max_llm_calls_month"] = payload.max_llm_calls_month
        if payload.max_position_usd is not None:
            sub.max_position_usd = payload.max_position_usd
            changes["max_position_usd"] = payload.max_position_usd
        if payload.subscription_active is not None:
            sub.is_active = payload.subscription_active
            changes["subscription_active"] = payload.subscription_active

    await _write_admin_audit(
        session,
        admin_user=admin,
        action="tenant.update",
        resource_type="tenant",
        resource_id=str(tenant_id),
        detail=changes,
        request=request,
    )
    await session.commit()
    await session.refresh(tenant)
    return await _build_tenant_read(session, tenant)


@router.post("/tenants/{tenant_id}/disable")
@audited(action="tenant.disable", resource_type="tenant", resource_id_param="tenant_id")
async def disable_tenant(
    tenant_id: uuid.UUID,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """禁用租户(停用订阅,不影响数据)。

    ASO-4.5:审计日志 + 事务提交由 ``@audited`` 装饰器统一处理,端点只做业务逻辑。
    """
    await bypass_rls(session)
    sub_row = await session.execute(
        select(Subscription)
        .where(Subscription.tenant_id == tenant_id)
        .order_by(Subscription.period_end.desc())
        .limit(1)
    )
    sub = sub_row.scalar_one_or_none()
    if sub is None:
        raise HTTPException(status_code=404, detail="租户订阅不存在")
    sub.is_active = False
    return {"id": str(tenant_id), "status": "disabled"}


@router.post("/tenants/{tenant_id}/enable")
@audited(action="tenant.enable", resource_type="tenant", resource_id_param="tenant_id")
async def enable_tenant(
    tenant_id: uuid.UUID,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """启用租户(恢复订阅)。

    ASO-4.5:审计日志 + 事务提交由 ``@audited`` 装饰器统一处理。
    """
    await bypass_rls(session)
    sub_row = await session.execute(
        select(Subscription)
        .where(Subscription.tenant_id == tenant_id)
        .order_by(Subscription.period_end.desc())
        .limit(1)
    )
    sub = sub_row.scalar_one_or_none()
    if sub is None:
        raise HTTPException(status_code=404, detail="租户订阅不存在")
    sub.is_active = True
    return {"id": str(tenant_id), "status": "active"}


@router.delete("/tenants/{tenant_id}")
@audited(action="tenant.delete", resource_type="tenant", resource_id_param="tenant_id")
async def delete_tenant(
    tenant_id: uuid.UUID,
    request: Request,
    confirm: bool = Query(False, description="危险操作,需 confirm=true"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """删除租户(危险操作,级联删除全部数据,需二次确认)。

    ASO-4.5:审计日志 + 事务提交由 ``@audited`` 装饰器统一处理。
    删除前的租户名通过 ``set_audit_detail`` 传递给装饰器写入 detail。
    """
    _require_confirm(confirm, "删除租户")
    await bypass_rls(session)
    row = await session.execute(select(Tenant).where(Tenant.id == tenant_id))
    tenant = row.scalar_one_or_none()
    if tenant is None:
        raise HTTPException(status_code=404, detail="租户不存在")

    # 捕获租户名供审计日志记录(删除后对象消失,无法事后查询)
    set_audit_detail(request, {"name": tenant.name})
    await session.delete(tenant)
    return {"id": str(tenant_id), "deleted": True}
