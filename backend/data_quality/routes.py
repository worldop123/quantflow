"""数据质量路由:清洗日志查询(供前端展示数据质量)。

路由前缀由 ``main.py`` 挂载到 ``/api/v1/data-quality``:
- GET /logs  本租户最近的数据清洗日志(分页 + 过滤,RLS 隔离)

数据清洗日志由 ``TraderEngine._log_data_quality`` 在每次决策前清洗行情时落库,
记录质量评分 / 异常点数 / 插值点数 / 是否低质量 / 异常明细。任意已认证角色可读
本租户记录(按 tenant_id 显式过滤)。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_db
from common.models import DataQualityLog, Role, User
from common.rls import set_tenant_id
from saas.dependencies import require_role

data_quality_router = APIRouter(prefix="/api/v1/data-quality", tags=["data-quality"])


# ---------------- schemas ----------------


class DataQualityLogItem(BaseModel):
    """数据清洗日志条目。"""

    id: uuid.UUID
    exchange: str
    symbol: str
    timeframe: str
    quality_score: float
    anomaly_count: int
    interpolated_count: int
    is_low_quality: bool
    anomalies_json: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class DataQualityLogListResponse(BaseModel):
    """数据清洗日志列表响应。"""

    items: list[DataQualityLogItem]
    total: int
    page: int
    page_size: int


# ---------------- 日志查询 ----------------


@data_quality_router.get("/logs", response_model=DataQualityLogListResponse)
async def list_data_quality_logs(
    symbol: str | None = Query(None, description="按交易对筛选"),
    exchange: str | None = Query(None, description="按交易所筛选"),
    is_low_quality: bool | None = Query(None, description="仅看低质量记录"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> DataQualityLogListResponse:
    """查询本租户最近的数据清洗日志(按 tenant_id 显式过滤,RLS 隔离)。"""
    await set_tenant_id(session, user.tenant_id)

    conditions = [DataQualityLog.tenant_id == user.tenant_id]
    if symbol:
        conditions.append(DataQualityLog.symbol == symbol)
    if exchange:
        conditions.append(DataQualityLog.exchange == exchange)
    if is_low_quality is not None:
        conditions.append(DataQualityLog.is_low_quality.is_(is_low_quality))

    count_stmt = select(func.count()).select_from(DataQualityLog).where(*conditions)
    total = (await session.execute(count_stmt)).scalar_one()

    limit = page_size
    offset = (page - 1) * page_size
    stmt = (
        select(DataQualityLog)
        .where(*conditions)
        .order_by(DataQualityLog.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await session.execute(stmt)
    items = list(result.scalars().all())
    return DataQualityLogListResponse(
        items=[DataQualityLogItem.model_validate(i) for i in items],
        total=int(total),
        page=page,
        page_size=page_size,
    )


__all__ = ["data_quality_router"]
