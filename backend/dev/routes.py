"""开发者专属路由(ASO-3.3)。

路由前缀 ``/api/v1/dev``,挂在 main.py。所有端点走 ``require_admin_or_developer``:

- ``GET /audit``           审计日志(developer 仅本租户,super_admin 跨租户)
- ``GET /decisions``        AI 决策日志(developer 仅本租户,super_admin 跨租户)
- ``GET /plugins/my``       我的插件提交(等价于 ``/plugins/submissions``,
                            但显式以当前用户 author_id 过滤,developer 与
                            super_admin 均仅看本人提交;给前端 /dev/plugins 用)

设计说明:
- developer 不 bypass RLS,所有查询在 RLS 约束下自动限定本租户数据;
- super_admin 走 ``require_admin_or_developer`` 内的 ``bypass_rls`` 分支,
  可见跨租户全量;
- 已有的 ``/api/v1/plugins/submissions`` 端点对 developer 自动按 author_id
  过滤,本模块的 ``/plugins/my`` 对 super_admin 也强制按 author_id 过滤,
  语义聚焦"我提交的"(super_admin 在 dev 视角也是 submitter)。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin_or_developer
from common.db import get_db
from common.models import AuditLog, DecisionLog, PluginSubmission, User

logger = logging.getLogger(__name__)

dev_router = APIRouter()


# ---------------- 响应模型 ----------------


class AuditLogRead(BaseModel):
    """审计日志条目(前端展示字段)。"""

    id: str
    tenant_id: str
    user_id: str | None = None
    user_email: str | None = None
    action: str
    resource_type: str | None = None
    resource_id: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
    ip: str | None = None
    created_at: datetime

    class Config:
        from_attributes = True


class AuditLogListResponse(BaseModel):
    """审计日志分页响应。"""

    items: list[AuditLogRead]
    total: int
    page: int
    page_size: int


class DecisionLogRead(BaseModel):
    """AI 决策日志条目。"""

    id: str
    tenant_id: str
    trader_id: str
    timestamp: datetime
    model: str
    prompt_summary: str
    decision_json: dict[str, Any] = Field(default_factory=dict)
    latency_ms: int | None = None

    class Config:
        from_attributes = True


class DecisionLogListResponse(BaseModel):
    """AI 决策日志分页响应。"""

    items: list[DecisionLogRead]
    total: int
    page: int
    page_size: int


class MySubmissionRead(BaseModel):
    """我的插件提交记录(开发者视角)。"""

    id: str
    name: str
    version: str
    type: str
    description: str = ""
    status: str
    submitted_at: datetime
    reviewed_at: datetime | None = None
    reviewer_notes: str = ""
    reject_reason: str = ""
    file_sha256: str
    size_bytes: int
    notes: str = ""
    published_plugin_name: str | None = None

    class Config:
        from_attributes = True


class MySubmissionListResponse(BaseModel):
    """我的插件提交列表响应。"""

    items: list[MySubmissionRead]
    total: int
    page: int
    page_size: int


# ---------------- 路由 ----------------


@dev_router.get("/audit", response_model=AuditLogListResponse)
async def list_dev_audit_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    search: str | None = Query(None, description="按 action 模糊搜索"),
    filter: str | None = Query(
        None, description="按 resource_type 或 action 前缀筛选"
    ),
    start: str | None = Query(None, description="起始时间 ISO8601"),
    end: str | None = Query(None, description="截止时间 ISO8601"),
    actor: User = Depends(require_admin_or_developer),
    session: AsyncSession = Depends(get_db),
) -> AuditLogListResponse:
    """开发者审计日志查询(ASO-3.3)。

    - developer:仅本租户(RLS 约束自动生效);
    - super_admin:跨租户(已在 require_admin_or_developer 内 bypass RLS)。

    与 ``/api/v1/admin/audit`` 区别:鉴权放宽到 developer,字段简化(无 tenant_name
    聚合,因 developer 单租户视角无需要);super_admin 仍可见全部。
    """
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

    stmt = stmt.order_by(AuditLog.created_at.desc())

    total = (
        await session.scalar(select(func.count()).select_from(stmt.subquery()))
        or 0
    )
    rows = await session.execute(
        stmt.offset((page - 1) * page_size).limit(page_size)
    )
    logs = rows.scalars().all()

    # 批量查 user_email(developer 视角看不到跨租户用户,但本租户用户可查)
    user_ids = {l.user_id for l in logs if l.user_id is not None}
    user_map: dict[uuid.UUID, str] = {}
    if user_ids:
        from common.models import User as UserModel

        u_rows = await session.execute(
            select(UserModel).where(UserModel.id.in_(user_ids))
        )
        user_map = {u.id: u.email for u in u_rows.scalars().all()}

    return AuditLogListResponse(
        items=[
            AuditLogRead(
                id=str(l.id),
                tenant_id=str(l.tenant_id),
                user_id=str(l.user_id) if l.user_id else None,
                user_email=user_map.get(l.user_id) if l.user_id else None,
                action=l.action,
                resource_type=l.resource_type,
                resource_id=l.resource_id,
                detail=dict(l.detail or {}),
                ip=l.ip,
                created_at=l.created_at,
            )
            for l in logs
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@dev_router.get("/decisions", response_model=DecisionLogListResponse)
async def list_dev_decisions(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    trader_id: uuid.UUID | None = Query(None, description="按交易员筛选"),
    actor: User = Depends(require_admin_or_developer),
    session: AsyncSession = Depends(get_db),
) -> DecisionLogListResponse:
    """开发者 AI 决策日志查询(ASO-3.3)。

    developer 仅可见本租户决策(RLS);super_admin 跨租户全量。
    """
    stmt = select(DecisionLog).order_by(DecisionLog.timestamp.desc())
    if trader_id is not None:
        stmt = stmt.where(DecisionLog.trader_id == trader_id)

    total = (
        await session.scalar(select(func.count()).select_from(stmt.subquery()))
        or 0
    )
    rows = await session.execute(
        stmt.offset((page - 1) * page_size).limit(page_size)
    )
    decisions = rows.scalars().all()

    return DecisionLogListResponse(
        items=[
            DecisionLogRead(
                id=str(d.id),
                tenant_id=str(d.tenant_id),
                trader_id=str(d.trader_id),
                timestamp=d.timestamp,
                model=d.model,
                prompt_summary=d.prompt_summary,
                decision_json=dict(d.decision_json or {}),
                latency_ms=getattr(d, "latency_ms", None),
            )
            for d in decisions
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@dev_router.get("/plugins/my", response_model=MySubmissionListResponse)
async def list_my_plugin_submissions(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    actor: User = Depends(require_admin_or_developer),
    session: AsyncSession = Depends(get_db),
) -> MySubmissionListResponse:
    """我的插件提交列表(ASO-3.3)。

    与 ``/api/v1/plugins/submissions`` 区别:
    - 后者对 developer 按 author_id 过滤,对 super_admin 返回全量(管理员视角);
    - 本端点对两者都按 ``author_id = actor.id`` 过滤(开发者视角),
      使 super_admin 在 /dev/plugins 页面也能聚焦"我提交的"。

    给前端 /dev/plugins 页面使用。
    """
    stmt = (
        select(PluginSubmission)
        .where(PluginSubmission.author_id == actor.id)
        .order_by(PluginSubmission.submitted_at.desc())
    )
    total = (
        await session.scalar(select(func.count()).select_from(stmt.subquery()))
        or 0
    )
    rows = await session.execute(
        stmt.offset((page - 1) * page_size).limit(page_size)
    )
    submissions = rows.scalars().all()

    return MySubmissionListResponse(
        items=[
            MySubmissionRead(
                id=str(s.id),
                name=s.name,
                version=s.version,
                type=s.type,
                description=s.description,
                status=s.status,
                submitted_at=s.submitted_at,
                reviewed_at=s.reviewed_at,
                reviewer_notes=s.reviewer_notes,
                reject_reason=s.reject_reason,
                file_sha256=s.file_sha256,
                size_bytes=s.size_bytes,
                notes=s.notes,
                published_plugin_name=s.published_plugin_name,
            )
            for s in submissions
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


__all__ = ["dev_router"]
