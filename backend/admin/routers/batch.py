"""批量操作路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from ai.trader_engine import get_trader_engine
from common.db import get_db
from common.models import Subscription, Tenant, Trader, User
from common.rls import bypass_rls

from ._shared import (
    BatchOperatePayload,
    BatchOperateResponse,
    _write_admin_audit,
)

router = APIRouter()


@router.post("/batch/{entity}", response_model=BatchOperateResponse)
async def batch_operate(
    entity: str,
    payload: BatchOperatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> BatchOperateResponse:
    """批量操作(批量启停 / 删除),支持 entity: tenants / users / traders。

    action 取值:enable / disable / delete / stop。危险操作需 payload.confirm=true。
    """
    await bypass_rls(session)
    valid_entities = {"tenants", "users", "traders"}
    if entity not in valid_entities:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的实体: {entity},可选 {valid_entities}",
        )

    dangerous = payload.action in ("delete", "disable", "stop")
    if dangerous and not payload.confirm:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"危险批量操作 {payload.action} 需要 confirm=true",
        )

    success_count = 0
    failed_count = 0
    errors: list[str] = []

    for raw_id in payload.ids:
        try:
            target_id = uuid.UUID(raw_id)
        except ValueError:
            failed_count += 1
            errors.append(f"非法 ID: {raw_id}")
            continue
        try:
            if entity == "tenants":
                await _batch_tenant(session, target_id, payload.action)
            elif entity == "users":
                await _batch_user(session, target_id, payload.action)
            else:
                await _batch_trader(session, target_id, payload.action)
            success_count += 1
        except Exception as exc:  # noqa: BLE001 - 单条失败不阻断批量
            failed_count += 1
            errors.append(f"{raw_id}: {exc}")

    await _write_admin_audit(
        session,
        admin_user=admin,
        action=f"batch.{entity}.{payload.action}",
        resource_type=entity,
        resource_id=None,
        detail={
            "ids": payload.ids,
            "success_count": success_count,
            "failed_count": failed_count,
        },
        request=request,
    )
    await session.commit()
    return BatchOperateResponse(
        entity=entity,
        action=payload.action,
        success_count=success_count,
        failed_count=failed_count,
        errors=errors,
    )


async def _batch_tenant(
    session: AsyncSession, tenant_id: uuid.UUID, action: str
) -> None:
    """批量操作租户分支。"""
    sub_row = await session.execute(
        select(Subscription)
        .where(Subscription.tenant_id == tenant_id)
        .order_by(Subscription.period_end.desc())
        .limit(1)
    )
    sub = sub_row.scalar_one_or_none()
    if sub is None:
        raise ValueError("租户订阅不存在")
    if action == "disable":
        sub.is_active = False
    elif action == "enable":
        sub.is_active = True
    elif action == "delete":
        t_row = await session.execute(select(Tenant).where(Tenant.id == tenant_id))
        t = t_row.scalar_one_or_none()
        if t is not None:
            await session.delete(t)
    else:
        raise ValueError(f"租户不支持的操作: {action}")


async def _batch_user(
    session: AsyncSession, user_id: uuid.UUID, action: str
) -> None:
    """批量操作用户分支。"""
    row = await session.execute(select(User).where(User.id == user_id))
    user = row.scalar_one_or_none()
    if user is None:
        raise ValueError("用户不存在")
    if action == "disable":
        user.is_active = False
    elif action == "enable":
        user.is_active = True
    elif action == "delete":
        await session.delete(user)
    else:
        raise ValueError(f"用户不支持的操作: {action}")


async def _batch_trader(
    session: AsyncSession, trader_id: uuid.UUID, action: str
) -> None:
    """批量操作交易员分支。"""
    row = await session.execute(select(Trader).where(Trader.id == trader_id))
    trader = row.scalar_one_or_none()
    if trader is None:
        raise ValueError("交易员不存在")
    if action == "stop":
        await get_trader_engine().stop_trader(trader_id, close_positions=False)
    elif action == "delete":
        await session.delete(trader)
    else:
        raise ValueError(f"交易员不支持的操作: {action}")
