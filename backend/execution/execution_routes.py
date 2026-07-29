"""执行层 API 路由:testnet 手动下单 / 订单查询 / 持仓查询 / 手动对账 / 交易员状态。

路由前缀 ``/api/v1/traders``,所有路由需 JWT 鉴权 + 租户上下文(RLS 自动隔离)。
testnet-trade 用于人工触发一笔 testnet 下单以验证全链路(决策 -> 风控 -> 下单 ->
回报 -> 持仓);orders / positions 供前端拉取该交易员的历史订单与当前持仓;
reconcile 供人工触发订单对账(断连恢复后补单 / 超时撤单);status 暴露交易员
运行态(running / paused / error / restarts)供前端实时展示。

无 mock:所有下单走真实 CCXT testnet API;无 API Key 时 ExecutionOrchestrator
委托的 ConnectionManager 会抛错,路由返回 400。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai.trader_engine import get_trader_engine
from common.db import get_db
from common.models import Order, Position, Role, Trader, TraderStatus
from execution.execution_orchestrator import get_execution_orchestrator
from execution.order_reconciler import get_order_reconciler
from saas.dependencies import require_role

execution_router = APIRouter(prefix="/api/v1/traders", tags=["execution"])

# 顶层订单 / 持仓聚合路由(跨交易员,租户级),供控制台概览页使用。
orders_router = APIRouter(prefix="/api/v1", tags=["execution"])


# ---------------- 请求 / 响应模型 ----------------


class TestnetTradeRequest(BaseModel):
    """手动 testnet 下单请求(验证全链路用)。

    action: buy / sell / close(close 需配合 side 指定平仓方向);
    side: long / short(现货统一 long;close 时 long->卖出平多,short->买入平空)。
    """

    action: str = Field(..., description="buy / sell / close")
    symbol: str
    side: str = Field("long", description="long / short")
    amount: float = Field(..., gt=0)
    price: float | None = Field(None, description="限价;为空则市价")
    take_profit: float | None = None
    stop_loss: float | None = None
    reason: str = ""


class OrderRead(BaseModel):
    """订单响应(Decimal 字段转为字符串避免前端精度丢失)。"""

    id: str
    exchange: str
    is_testnet: bool
    symbol: str
    trade_type: str
    side: str
    order_type: str
    amount: str
    price: str | None
    client_order_id: str
    exchange_order_id: str | None
    status: str
    filled_amount: str
    avg_price: str | None
    created_at: str
    updated_at: str


class PositionRead(BaseModel):
    """持仓响应。"""

    id: str
    exchange: str
    symbol: str
    trade_type: str
    side: str
    amount: str
    entry_price: str
    current_price: str | None
    unrealized_pnl: str
    realized_pnl: str
    leverage: int
    status: str
    opened_at: str
    closed_at: str | None


def _order_to_read(o: Order) -> OrderRead:
    """Order ORM -> OrderRead。"""
    return OrderRead(
        id=str(o.id),
        exchange=o.exchange.value if hasattr(o.exchange, "value") else str(o.exchange),
        is_testnet=o.is_testnet,
        symbol=o.symbol,
        trade_type=o.trade_type,
        side=o.side,
        order_type=o.order_type,
        amount=str(o.amount),
        price=str(o.price) if o.price is not None else None,
        client_order_id=o.client_order_id,
        exchange_order_id=o.exchange_order_id,
        status=o.status,
        filled_amount=str(o.filled_amount),
        avg_price=str(o.avg_price) if o.avg_price is not None else None,
        created_at=o.created_at.isoformat() if o.created_at else "",
        updated_at=o.updated_at.isoformat() if o.updated_at else "",
    )


def _position_to_read(p: Position) -> PositionRead:
    """Position ORM -> PositionRead。"""
    return PositionRead(
        id=str(p.id),
        exchange=p.exchange.value if hasattr(p.exchange, "value") else str(p.exchange),
        symbol=p.symbol,
        trade_type=(
            p.trade_type.value if hasattr(p.trade_type, "value") else str(p.trade_type)
        ),
        side=p.side,
        amount=str(p.amount),
        entry_price=str(p.entry_price),
        current_price=str(p.current_price) if p.current_price is not None else None,
        unrealized_pnl=str(p.unrealized_pnl),
        realized_pnl=str(p.realized_pnl),
        leverage=p.leverage,
        status=p.status.value if hasattr(p.status, "value") else str(p.status),
        opened_at=p.opened_at.isoformat() if p.opened_at else "",
        closed_at=p.closed_at.isoformat() if p.closed_at else None,
    )


# ---------------- 辅助:加载交易员并校验归属 ----------------


async def _load_trader_or_404(
    session: AsyncSession,
    trader_id: uuid.UUID,
    tenant_id: uuid.UUID,
) -> Trader:
    """加载交易员,RLS 已按 tenant_id 隔离;不存在则 404。"""
    result = await session.execute(
        select(Trader).where(Trader.id == trader_id)
    )
    trader = result.scalar_one_or_none()
    if trader is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="交易员不存在或无权访问",
        )
    # 双重校验:RLS 已隔离,显式比对 tenant_id 防御编程
    if trader.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="交易员不存在或无权访问",
        )
    return trader


# ---------------- 路由 ----------------


@execution_router.post(
    "/{trader_id}/testnet-trade",
    response_model=dict[str, Any],
    status_code=status.HTTP_200_OK,
)
async def testnet_trade(
    trader_id: uuid.UUID,
    payload: TestnetTradeRequest,
    user=Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """手动触发一笔 testnet 下单(验证 AI 决策 -> 风控 -> 下单 -> 回报 -> 持仓 全链路)。

    构造 ``AgentDecision`` 并委托 ``ExecutionOrchestrator.execute_decision`` 执行。
    testnet 标志从交易员配置(``Trader.config['is_testnet']``)透传,执行逻辑与实盘一致。
    无 API Key 时 ConnectionManager 抛错,返回 400。

    M5(2026-07-26):端点名为 ``testnet-trade``,强制要求交易员 ``is_testnet=True``。
    原实现 ``is_testnet`` 由 trader.config 决定,主网交易员调用本端点会下真实主网单
    (端点名误导)。现显式拒绝主网交易员,杜绝通过"测试"端点误下真仓。
    若需手动主网下单,请走专用的实盘下单端点并二次确认。
    """
    from ai.agents.orchestrator import AgentDecision  # 局部导入避免循环

    trader = await _load_trader_or_404(session, trader_id, user.tenant_id)

    if trader.status == TraderStatus.stopped:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="交易员已停止,无法下单",
        )

    # M5:本端点仅允许 testnet 交易员,拒绝主网交易员(防误下真仓)。
    if not bool(trader.config.get("is_testnet", False)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该交易员为主网配置(is_testnet=false),testnet-trade 端点拒绝执行。"
            "请使用 testnet 交易员,或走专用实盘下单端点。",
        )

    # 构造 AgentDecision
    decision = AgentDecision(
        action=payload.action,
        symbol=payload.symbol,
        side=payload.side,
        amount=payload.amount,
        price=payload.price,
        take_profit=payload.take_profit,
        stop_loss=payload.stop_loss,
        confidence=1.0,
        reason=payload.reason or "manual-testnet-trade",
        model="manual",
    )

    # 构造执行上下文并委托编排器
    context = get_execution_orchestrator().build_context_from_trader(trader)

    # 关键:在 rollback 前提取所有 ORM 对象的标量值(user.tenant_id / trader 字段等),
    # 因为 rollback 会 expire 所有 ORM 对象,块外访问会触发懒加载 → greenlet 异常。
    tenant_id_snapshot = user.tenant_id

    # get_db 依赖会在正常退出时 commit;此处下单需独立事务,先关闭 get_db 事务
    await session.rollback()

    try:
        resp = await get_execution_orchestrator().execute_decision(
            tenant_id_snapshot, trader_id, decision, context
        )
    except Exception as exc:  # noqa: BLE001 - 下单失败返回 400(如无 API Key)
        # 记录完整 traceback 便于定位 greenlet / session / ORM 懒加载类问题
        import logging as _logging
        _logging.getLogger(__name__).exception(
            "testnet-trade 下单失败 trader=%s cid symbol=%s action=%s",
            trader_id, payload.symbol, payload.action,
        )
        # H14:异常详情脱敏(原 f"下单失败: {exc}" 泄露 SQL/路径/Key 片段)
        from common.errors import safe_http_detail

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=safe_http_detail(exc, "下单失败,请检查参数或稍后重试", context="testnet-trade"),
        ) from exc

    if resp is None:
        return {
            "trader_id": str(trader_id),
            "executed": False,
            "reason": "决策未触发下单(hold / 风控拦截 / 下单失败)",
        }

    return {
        "trader_id": str(trader_id),
        "executed": True,
        "order_id": resp.order_id,
        "client_order_id": resp.client_order_id,
        "status": resp.status,
        "filled_amount": resp.filled_amount,
        "avg_price": resp.avg_price,
        "is_testnet": bool(context.get("is_testnet", False)),
    }


@execution_router.get(
    "/{trader_id}/orders",
    response_model=list[OrderRead],
)
async def list_orders(
    trader_id: uuid.UUID,
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> list[OrderRead]:
    """查询某交易员的历史订单。

    订单与交易员的关联存储在 ``Order.raw["_trader_id"]``(JSONB),通过 PostgreSQL
    ``->>`` 操作符过滤。RLS 已按 tenant_id 隔离。
    """
    # 先校验交易员存在且归属当前租户
    await _load_trader_or_404(session, trader_id, user.tenant_id)

    result = await session.execute(
        select(Order)
        .where(
            Order.tenant_id == user.tenant_id,
            # JSONB 路径查询:raw->>'_trader_id' = trader_id
            Order.raw.op("->>")("_trader_id") == str(trader_id),
        )
        .order_by(Order.created_at.desc())
    )
    orders = list(result.scalars().all())
    return [_order_to_read(o) for o in orders]


@execution_router.get(
    "/{trader_id}/positions",
    response_model=list[PositionRead],
)
async def list_positions(
    trader_id: uuid.UUID,
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> list[PositionRead]:
    """查询某交易员的持仓(含已平仓历史)。

    Position.trader_id 外键直接关联 traders.id,可直查。RLS 已按 tenant_id 隔离。
    """
    await _load_trader_or_404(session, trader_id, user.tenant_id)

    result = await session.execute(
        select(Position)
        .where(
            Position.tenant_id == user.tenant_id,
            Position.trader_id == trader_id,
        )
        .order_by(Position.opened_at.desc())
    )
    positions = list(result.scalars().all())
    return [_position_to_read(p) for p in positions]


@execution_router.post(
    "/{trader_id}/reconcile",
    response_model=dict[str, Any],
)
async def reconcile_trader(
    trader_id: uuid.UUID,
    user=Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """手动触发某交易员的订单对账(断连恢复 / 补单 / 超时撤单)。

    委托 ``OrderReconciler.reconcile_tenant`` 扫描该租户的未终结订单,以交易所为
    唯一真实来源更新本地状态,不重复不漏单。
    """
    await _load_trader_or_404(session, trader_id, user.tenant_id)

    # 关键:在 rollback 前快照 user.tenant_id。rollback 会 expire 所有 ORM 对象,
    # 之后访问 user.tenant_id 会触发懒加载 → greenlet 异常(与 testnet_trade 同根因)。
    tenant_id_snapshot = user.tenant_id

    # 对账使用独立事务,先释放 get_db 会话
    await session.rollback()

    reconciler = get_order_reconciler()
    summary = await reconciler.reconcile_tenant(tenant_id_snapshot)
    summary["trader_id"] = str(trader_id)
    return summary


@execution_router.get(
    "/{trader_id}/status",
    response_model=dict[str, Any],
)
async def trader_status(
    trader_id: uuid.UUID,
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
) -> dict[str, Any]:
    """查询交易员运行状态(running / paused / error / restarts / last_error)。

    合并内存 worker 运行态与 DB 持久状态,供前端实时展示。

    H9(2026-07-26):传入 ``user.tenant_id`` 按租户过滤,防止跨租户 IDOR 枚举。
    super_admin 传 None 走系统级查询(向后兼容)。
    """
    from common.models import Role as _Role

    # super_admin 系统级查询(不按租户过滤);其余角色按租户隔离
    tenant_filter = None if user.role == _Role.super_admin else user.tenant_id
    return await get_trader_engine().get_trader_status(trader_id, tenant_filter)


@orders_router.get("/orders", response_model=list[OrderRead])
async def list_tenant_orders(
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
    session: AsyncSession = Depends(get_db),
    limit: int = 200,
) -> list[OrderRead]:
    """查询当前租户全部订单(跨交易员),供控制台概览页使用。

    RLS 已按 tenant_id 隔离,仅返回当前租户的订单,按创建时间倒序,默认 200 条上限 1000。
    """
    result = await session.execute(
        select(Order)
        .where(Order.tenant_id == user.tenant_id)
        .order_by(Order.created_at.desc())
        .limit(min(max(limit, 1), 1000))
    )
    orders = list(result.scalars().all())
    return [_order_to_read(o) for o in orders]


__all__ = ["execution_router", "orders_router"]
