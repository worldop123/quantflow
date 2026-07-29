"""审计日志查询路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.db import get_db
from common.models import AuditLog, Tenant, User
from common.rls import bypass_rls

from ._shared import AuditLogAdminRead

router = APIRouter()


@router.get("/audit-logs")
async def list_audit_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    search: str | None = Query(None, description="按 action 搜索"),
    # M10:排序字段白名单,防 getattr 任意列。
    sort: Literal["created_at", "action", "resource_type", "ip"] = Query("created_at"),
    order: Literal["asc", "desc"] = Query("desc"),
    filter: str | None = Query(
        None, description="按 resource_type 或 action 前缀筛选"
    ),
    start: str | None = Query(None, description="起始时间 ISO8601"),
    end: str | None = Query(None, description="截止时间 ISO8601"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """审计日志全量查询(分页 / 筛选 / 搜索 / 时间范围)。"""
    await bypass_rls(session)

    stmt = select(AuditLog)
    if search:
        stmt = stmt.where(AuditLog.action.ilike(f"%{search}%"))
    if filter:
        stmt = stmt.where(
            or_(
                AuditLog.resource_type == filter,
                AuditLog.action.ilike(f"%{filter}%"),
            )
        )
    if start:
        try:
            start_dt = datetime.fromisoformat(start)
            stmt = stmt.where(AuditLog.created_at >= start_dt)
        except ValueError:
            pass
    if end:
        try:
            end_dt = datetime.fromisoformat(end)
            stmt = stmt.where(AuditLog.created_at <= end_dt)
        except ValueError:
            pass

    sort_col = getattr(AuditLog, sort, AuditLog.created_at)
    stmt = stmt.order_by(sort_col.desc() if order == "desc" else sort_col.asc())

    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await session.execute(
        stmt.offset((page - 1) * page_size).limit(page_size)
    )
    logs = rows.scalars().all()

    # 批量查询关联的租户名与用户邮箱
    tenant_ids = {l.tenant_id for l in logs}
    user_ids = {l.user_id for l in logs if l.user_id is not None}
    tenant_map: dict[uuid.UUID, str] = {}
    user_map: dict[uuid.UUID, str] = {}
    if tenant_ids:
        t_rows = await session.execute(
            select(Tenant).where(Tenant.id.in_(tenant_ids))
        )
        tenant_map = {t.id: t.name for t in t_rows.scalars().all()}
    if user_ids:
        u_rows = await session.execute(select(User).where(User.id.in_(user_ids)))
        user_map = {u.id: u.email for u in u_rows.scalars().all()}

    items = [
        AuditLogAdminRead(
            id=str(l.id),
            tenant_id=str(l.tenant_id),
            tenant_name=tenant_map.get(l.tenant_id, ""),
            user_id=str(l.user_id) if l.user_id else None,
            user_email=user_map.get(l.user_id, "") if l.user_id else "",
            action=l.action,
            resource_type=l.resource_type,
            resource_id=l.resource_id,
            detail=l.detail or {},
            ip=l.ip,
            created_at=l.created_at.isoformat() if l.created_at else "",
        )
        for l in logs
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}
