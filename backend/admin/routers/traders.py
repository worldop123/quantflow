"""交易员管理路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from ai.trader_engine import get_trader_engine
from common.db import get_db
from common.errors import sanitize_error_detail
from common.models import Tenant, Trader, TraderStatus, User
from common.rls import bypass_rls

from ._shared import (
    TraderAdminRead,
    _enum_val,
    _require_confirm,
    _write_admin_audit,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/traders")
async def list_traders(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=500),
    search: str | None = Query(None, description="按名称搜索"),
    # M10:排序字段白名单,防 getattr 任意列。
    sort: Literal["created_at", "name", "exchange", "status", "capital_usd", "started_at"] = Query("created_at"),
    order: Literal["asc", "desc"] = Query("desc"),
    filter: str | None = Query(None, description="按 status 筛选"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """全部交易员列表(跨租户,分页 / 搜索 / 筛选)。"""
    await bypass_rls(session)

    stmt = select(Trader)
    if search:
        stmt = stmt.where(Trader.name.ilike(f"%{search}%"))
    if filter:
        try:
            status_filter = TraderStatus(filter)
            stmt = stmt.where(Trader.status == status_filter)
        except ValueError:
            pass

    sort_col = getattr(Trader, sort, Trader.created_at)
    stmt = stmt.order_by(sort_col.desc() if order == "desc" else sort_col.asc())

    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await session.execute(
        stmt.offset((page - 1) * page_size).limit(page_size)
    )
    traders = rows.scalars().all()

    tenant_ids = {t.tenant_id for t in traders}
    tenant_map: dict[uuid.UUID, str] = {}
    if tenant_ids:
        t_rows = await session.execute(
            select(Tenant).where(Tenant.id.in_(tenant_ids))
        )
        tenant_map = {t.id: t.name for t in t_rows.scalars().all()}

    items = [
        TraderAdminRead(
            id=str(t.id),
            name=t.name,
            tenant_id=str(t.tenant_id),
            tenant_name=tenant_map.get(t.tenant_id, ""),
            user_id=str(t.user_id),
            exchange=_enum_val(t.exchange),
            trade_type=_enum_val(t.trade_type),
            symbols=list(t.symbols or []),
            strategy_plugin=t.strategy_plugin,
            llm_model=t.llm_model,
            risk_level=_enum_val(t.risk_level),
            capital_usd=float(t.capital_usd),
            status=_enum_val(t.status),
            created_at=t.created_at.isoformat() if t.created_at else "",
        )
        for t in traders
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/traders/{trader_id}/stop")
async def force_stop_trader(
    trader_id: uuid.UUID,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """强制停止交易员(管理员跨租户操作)。"""
    await bypass_rls(session)
    row = await session.execute(select(Trader).where(Trader.id == trader_id))
    trader = row.scalar_one_or_none()
    if trader is None:
        raise HTTPException(status_code=404, detail="交易员不存在")

    try:
        await get_trader_engine().stop_trader(trader_id, close_positions=False)
    except Exception as exc:  # noqa: BLE001 - 强制停止失败仍记录审计
        logger.warning("管理员强制停止交易员 %s 异常: %s", trader_id, exc)

    await _write_admin_audit(
        session,
        admin_user=admin,
        action="trader.force_stop",
        resource_type="trader",
        resource_id=str(trader_id),
        detail={"name": trader.name, "tenant_id": str(trader.tenant_id)},
        request=request,
    )
    await session.commit()
    return {"id": str(trader_id), "status": "stopped"}


@router.post("/traders/{trader_id}/start")
async def force_start_trader(
    trader_id: uuid.UUID,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """管理员跨租户启动交易员(委托 ``TraderEngine.start_trader``)。

    启动失败(策略插件加载失败 / 状态非法)返回 400,审计日志仍记录尝试。
    """
    await bypass_rls(session)
    row = await session.execute(select(Trader).where(Trader.id == trader_id))
    trader = row.scalar_one_or_none()
    if trader is None:
        raise HTTPException(status_code=404, detail="交易员不存在")

    try:
        await get_trader_engine().start_trader(trader_id)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=sanitize_error_detail(exc, context="admin.force_start_trader"),
        ) from exc

    await _write_admin_audit(
        session,
        admin_user=admin,
        action="trader.force_start",
        resource_type="trader",
        resource_id=str(trader_id),
        detail={"name": trader.name, "tenant_id": str(trader.tenant_id)},
        request=request,
    )
    await session.commit()
    await session.refresh(trader)
    return {"id": str(trader_id), "status": _enum_val(trader.status)}


@router.post("/traders/{trader_id}/pause")
async def force_pause_trader(
    trader_id: uuid.UUID,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """管理员跨租户暂停交易员(委托 ``TraderEngine.pause_trader``,worker 保留但不决策)。"""
    await bypass_rls(session)
    row = await session.execute(select(Trader).where(Trader.id == trader_id))
    trader = row.scalar_one_or_none()
    if trader is None:
        raise HTTPException(status_code=404, detail="交易员不存在")

    try:
        await get_trader_engine().pause_trader(trader_id)
    except Exception as exc:  # noqa: BLE001 - 暂停失败仍记录审计
        logger.warning("管理员暂停交易员 %s 异常: %s", trader_id, exc)

    await _write_admin_audit(
        session,
        admin_user=admin,
        action="trader.force_pause",
        resource_type="trader",
        resource_id=str(trader_id),
        detail={"name": trader.name, "tenant_id": str(trader.tenant_id)},
        request=request,
    )
    await session.commit()
    await session.refresh(trader)
    return {"id": str(trader_id), "status": _enum_val(trader.status)}


@router.delete("/traders/{trader_id}")
async def admin_delete_trader(
    trader_id: uuid.UUID,
    request: Request,
    confirm: bool = Query(False, description="危险操作二次确认"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """管理员跨租户删除交易员(危险操作,需 ?confirm=true)。

    先停止运行中的 worker(若有),再从 DB 删除记录。关联订单 / 持仓 / 决策日志
    由外键级联或保留为历史(取决于表定义)。
    """
    _require_confirm(confirm, "删除交易员")
    await bypass_rls(session)
    row = await session.execute(select(Trader).where(Trader.id == trader_id))
    trader = row.scalar_one_or_none()
    if trader is None:
        raise HTTPException(status_code=404, detail="交易员不存在")

    # 先停止 worker(若运行中),释放行情订阅与协程
    if trader.status != TraderStatus.stopped:
        try:
            await get_trader_engine().stop_trader(trader_id, close_positions=False)
        except Exception as exc:  # noqa: BLE001 - 停止失败不阻断删除
            logger.warning("删除前停止交易员 %s 异常: %s", trader_id, exc)

    await _write_admin_audit(
        session,
        admin_user=admin,
        action="trader.delete",
        resource_type="trader",
        resource_id=str(trader_id),
        detail={"name": trader.name, "tenant_id": str(trader.tenant_id)},
        request=request,
    )
    # stop_trader 在独立事务中改了 status,本会话需重新同步后再删
    await session.refresh(trader)
    await session.delete(trader)
    await session.commit()
    return {"id": str(trader_id), "deleted": True}
