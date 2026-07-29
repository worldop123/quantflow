"""机会扫描路由:机会列表 / 详情 / 手动触发 / 租户调度日志。

路由前缀由 ``main.py`` 挂载到 ``/api/v1/scanner``:
- GET    /opportunities                          机会列表(分页 + 过滤,全局公开)
- GET    /opportunities/{opportunity_id}         机会详情
- POST   /opportunities/{opportunity_id}/dispatch 手动触发(限定本租户交易员)
- GET    /logs                                   本租户调度日志(RLS 隔离)

权限:
- 机会列表 / 详情:任意已认证角色可读(机会为全市场公共情报);
- 手动触发:trader / tenant_admin;
- 调度日志:任意已认证角色(仅可见本租户记录,RLS 强制隔离)。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_db
from common.models import Opportunity, OpportunityLog, Role, User
from common.rls import set_tenant_id
from saas.dependencies import require_role
from scanner.dispatcher import get_dispatcher
from scanner.opportunity_scanner import get_scanner

scanner_router = APIRouter(prefix="/api/v1/scanner", tags=["opportunity-scanner"])


# ---------------- schemas ----------------


class OpportunityItem(BaseModel):
    """机会摘要(列表 / 详情共用)。"""

    id: uuid.UUID
    signal_type: str
    exchange: str | None = None
    symbol: str
    side: str
    score: float
    confidence: float
    detail: dict[str, Any] = Field(default_factory=dict)
    status: str
    created_at: datetime
    expires_at: datetime | None = None

    model_config = {"from_attributes": True}


class OpportunityListResponse(BaseModel):
    """机会列表响应。"""

    items: list[OpportunityItem]
    total: int
    page: int
    page_size: int


class DispatchResponse(BaseModel):
    """手动触发响应。"""

    opportunity_id: uuid.UUID
    matched: int
    dispatched: int
    logs: list[dict[str, Any]] = Field(default_factory=list)


class OpportunityLogItem(BaseModel):
    """调度日志条目(租户隔离)。"""

    id: uuid.UUID
    trader_id: uuid.UUID | None = None
    opportunity_id: uuid.UUID
    signal_type: str
    symbol: str
    action: str
    dispatched: bool
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    model_config = {"from_attributes": True}


class OpportunityLogListResponse(BaseModel):
    """调度日志列表响应。"""

    items: list[OpportunityLogItem]
    total: int
    page: int
    page_size: int


# ---------------- 辅助 ----------------


def _to_item(opp: Opportunity) -> OpportunityItem:
    """ORM -> 机会摘要。"""
    return OpportunityItem(
        id=opp.id,
        signal_type=opp.signal_type,
        exchange=opp.exchange,
        symbol=opp.symbol,
        side=opp.side,
        score=float(opp.score or 0.0),
        confidence=float(opp.confidence or 0.0),
        detail=dict(opp.detail or {}),
        status=opp.status,
        created_at=opp.created_at,
        expires_at=opp.expires_at,
    )


# ---------------- 机会列表 / 详情 ----------------


@scanner_router.get("/opportunities", response_model=OpportunityListResponse)
async def list_opportunities(
    signal_type: str | None = Query(None, description="按信号类型筛选(TREND/ARB/MAKING/VOL_SIGNAL)"),
    symbol: str | None = Query(None, description="按交易对筛选"),
    exchange: str | None = Query(None, description="按交易所筛选"),
    status_filter: str | None = Query(None, alias="status", description="按状态筛选(open/dispatched/expired/dismissed)"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> OpportunityListResponse:
    """浏览机会列表(全局公共情报,任意已认证角色可读)。"""
    limit = page_size
    offset = (page - 1) * page_size
    items, total = await get_scanner().list_opportunities(
        signal_type=signal_type,
        symbol=symbol,
        status_filter=status_filter,
        exchange=exchange,
        limit=limit,
        offset=offset,
    )
    return OpportunityListResponse(
        items=[_to_item(o) for o in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@scanner_router.get(
    "/opportunities/{opportunity_id}", response_model=OpportunityItem
)
async def get_opportunity(
    opportunity_id: uuid.UUID,
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> OpportunityItem:
    """获取机会详情。"""
    opp = await session.get(Opportunity, opportunity_id)
    if opp is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="机会不存在")
    return _to_item(opp)


# ---------------- 手动触发 ----------------


@scanner_router.post(
    "/opportunities/{opportunity_id}/dispatch", response_model=DispatchResponse
)
async def manual_dispatch(
    opportunity_id: uuid.UUID,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> DispatchResponse:
    """手动触发机会:仅调度当前租户名下运行中的匹配交易员。

    自动扫描命中时已自动触发;此接口供用户对未自动命中或需重试的机会手动调度。
    调度日志 action 标记为 ``manual``。
    """
    opp = await session.get(Opportunity, opportunity_id)
    if opp is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="机会不存在")

    dispatcher = get_dispatcher()
    result = await dispatcher.dispatch(
        opp, tenant_filter=user.tenant_id, action="manual"
    )
    return DispatchResponse(
        opportunity_id=opportunity_id,
        matched=int(result.get("matched", 0)),
        dispatched=int(result.get("dispatched", 0)),
        logs=list(result.get("logs", [])),
    )


# ---------------- 调度日志(租户隔离) ----------------


@scanner_router.get("/logs", response_model=OpportunityLogListResponse)
async def list_logs(
    signal_type: str | None = Query(None, description="按信号类型筛选"),
    symbol: str | None = Query(None, description="按交易对筛选"),
    trader_id: uuid.UUID | None = Query(None, description="按交易员筛选"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> OpportunityLogListResponse:
    """查询本租户的机会调度日志(RLS 强制隔离,仅可见本租户记录)。"""
    await set_tenant_id(session, user.tenant_id)

    conditions = [OpportunityLog.tenant_id == user.tenant_id]
    if signal_type:
        conditions.append(OpportunityLog.signal_type == signal_type)
    if symbol:
        conditions.append(OpportunityLog.symbol == symbol)
    if trader_id:
        conditions.append(OpportunityLog.trader_id == trader_id)

    from sqlalchemy import func

    count_stmt = select(func.count()).select_from(OpportunityLog).where(*conditions)
    total = (await session.execute(count_stmt)).scalar_one()

    limit = page_size
    offset = (page - 1) * page_size
    stmt = (
        select(OpportunityLog)
        .where(*conditions)
        .order_by(OpportunityLog.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await session.execute(stmt)
    items = list(result.scalars().all())
    return OpportunityLogListResponse(
        items=[OpportunityLogItem.model_validate(it) for it in items],
        total=int(total),
        page=page,
        page_size=page_size,
    )


__all__ = ["scanner_router"]
