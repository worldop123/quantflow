"""全局看板路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.db import get_db
from common.models import DecisionLog, Notification, Order, Tenant, Trader, TraderStatus, User
from common.rls import bypass_rls

from ._shared import DashboardResponse

router = APIRouter()


@router.get("/dashboard", response_model=DashboardResponse)
async def get_dashboard(
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> DashboardResponse:
    """全局看板:总租户数 / 活跃交易员数 / 总交易量 / 系统健康 / 今日 LLM 调用量 / 告警数。"""
    await bypass_rls(session)

    # 租户数
    total_tenants = await session.scalar(select(func.count(Tenant.id))) or 0
    # 交易员数(活跃 = running)
    total_traders = await session.scalar(select(func.count(Trader.id))) or 0
    active_traders = (
        await session.scalar(
            select(func.count(Trader.id)).where(Trader.status == TraderStatus.running)
        )
        or 0
    )
    # 用户数
    total_users = await session.scalar(select(func.count(User.id))) or 0

    # 今日 LLM 调用量(DecisionLog 今日条数)
    now_utc = datetime.now(timezone.utc)
    today_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    today_llm_calls = (
        await session.scalar(
            select(func.count(DecisionLog.id)).where(
                DecisionLog.timestamp >= today_start
            )
        )
        or 0
    )

    # 总交易量(订单成交额近似:sum(filled_amount * avg_price))
    vol_row = await session.execute(
        select(
            func.coalesce(func.sum(Order.filled_amount * Order.avg_price), 0)
        )
    )
    total_volume = float(vol_row.scalar() or 0)

    # 告警数(风控 / 熔断 / 保证金类通知)
    alert_types = (
        "risk_circuit_break",
        "margin_call",
        "liquidation_warning",
        "ghost_position",
        "exception_recovery",
    )
    alerts_count = (
        await session.scalar(
            select(func.count(Notification.id)).where(
                Notification.type.in_(alert_types)
            )
        )
        or 0
    )

    # LLM 调用量近 7 天趋势
    trend: list[dict[str, Any]] = []
    for i in range(6, -1, -1):
        day = (now_utc - timedelta(days=i)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        day_end = day + timedelta(days=1)
        count = (
            await session.scalar(
                select(func.count(DecisionLog.id)).where(
                    DecisionLog.timestamp >= day,
                    DecisionLog.timestamp < day_end,
                )
            )
            or 0
        )
        trend.append({"date": day.strftime("%m-%d"), "calls": count})

    # 最近 10 条告警
    alerts_rows = await session.execute(
        select(Notification)
        .where(Notification.type.in_(alert_types))
        .order_by(Notification.created_at.desc())
        .limit(10)
    )
    recent_alerts = [
        {
            "id": str(n.id),
            "type": n.type,
            "title": n.title,
            "created_at": n.created_at.isoformat() if n.created_at else "",
        }
        for n in alerts_rows.scalars().all()
    ]

    # 系统健康(简单判定:有告警则 warning,否则 healthy)
    system_health = "warning" if alerts_count > 0 else "healthy"

    return DashboardResponse(
        total_tenants=total_tenants,
        active_traders=active_traders,
        total_traders=total_traders,
        total_users=total_users,
        today_llm_calls=today_llm_calls,
        total_trade_volume_usd=total_volume,
        alerts_count=alerts_count,
        system_health=system_health,
        llm_trend=trend,
        resource_usage={"note": "生产环境可对接 node_exporter / cAdvisor"},
        recent_alerts=recent_alerts,
    )
