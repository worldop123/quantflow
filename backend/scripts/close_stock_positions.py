"""关闭指定 symbol 的实盘持仓(用于紧急清理股票仓位)。

用法:python close_stock_positions.py CRWD/USDT:USDT
会查找该 symbol 的所有 open 实盘持仓,下市价平仓单,并标记 DB 为 closed。
"""
import asyncio
import sys
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Position as P, PositionStatus, Exchange, Trader
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType
from execution.order_manager import OrderManager


async def close_one(pos: P, trader: Trader | None):
    """平掉一个持仓,返回 (success, msg)。"""
    tenant_id = pos.tenant_id
    config = (trader.config or {}) if trader else {}
    is_testnet = bool(config.get("is_testnet", False))
    amount = float(pos.amount or 0)
    if amount <= 0:
        return False, "amount<=0"

    tt = TradeType(pos.trade_type.value) if pos.trade_type else TradeType.futures
    close_side = OrderSide.sell if (pos.side or "long") == "long" else OrderSide.buy
    om = OrderManager()
    req = OrderRequest(
        exchange=pos.exchange.value,
        symbol=pos.symbol,
        trade_type=tt,
        side=close_side,
        order_type=OrderType.market,
        amount=amount,
        is_testnet=is_testnet,
        reduce_only=(tt != TradeType.spot),
        client_order_id=om._gen_client_order_id(tenant_id, tag="cls"),
    )
    try:
        async with AsyncSessionLocal() as session:
            resp = await om.place_order(session, tenant_id, req)
            await session.commit()
        close_price = float(resp.avg_price or 0) if resp and resp.avg_price else 0.0
        # 标记 DB closed
        async with AsyncSessionLocal() as session:
            db_pos = await session.get(P, pos.id)
            if db_pos:
                db_pos.status = PositionStatus.closed
                db_pos.closed_at = datetime.now(tz=timezone.utc)
                db_pos.current_price = close_price or float(db_pos.current_price or 0)
                entry = float(db_pos.entry_price or 0)
                lev = int(db_pos.leverage or 1)
                if entry > 0 and close_price > 0:
                    if (db_pos.side or "long") == "long":
                        raw = (close_price - entry) / entry
                    else:
                        raw = (entry - close_price) / entry
                    # 已实现盈亏 = 名义 * 价格变动% (名义 = amount * entry / leverage)
                    notional = amount * entry
                    db_pos.realized_pnl = round(raw * notional, 6)
                db_pos.protection_mode = "manual_close"
            await session.commit()
        pnl = float(db_pos.realized_pnl or 0) if db_pos else 0
        return True, f"平仓成功 close_price={close_price} pnl={pnl:+.4f}"
    except Exception as exc:
        err = str(exc)
        # 幽灵自愈:交易所报无持仓
        markers = ("51169", "don't have any positions", "unknown position sent",
                   "no position to reduce", "position is zero")
        if any(m.lower() in err.lower() for m in markers):
            async with AsyncSessionLocal() as session:
                db_pos = await session.get(P, pos.id)
                if db_pos:
                    db_pos.status = PositionStatus.closed
                    db_pos.closed_at = datetime.now(tz=timezone.utc)
                    db_pos.protection_mode = "ghost_heal"
                await session.commit()
            return True, f"幽灵自愈(交易所无持仓): {err[:120]}"
        return False, f"平仓失败: {err[:200]}"


async def main():
    target = sys.argv[1] if len(sys.argv) > 1 else "CRWD/USDT:USDT"
    print(f"=== 查找并关闭 {target} 实盘持仓 ===")
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(P, Trader).join(Trader, P.trader_id == Trader.id, isouter=True)
            .where(P.status == PositionStatus.open, P.symbol == target)
        )
        rows = r.all()
    if not rows:
        print(f"没有找到 {target} 的 open 持仓")
        return
    for pos, trader in rows:
        tn = bool((trader.config or {}).get("is_testnet")) if trader else False
        if tn:
            continue
        print(f"  关闭 {pos.exchange.value} {pos.symbol} side={pos.side} amt={float(pos.amount or 0)} entry={float(pos.entry_price or 0)}")
        ok, msg = await close_one(pos, trader)
        status = "OK" if ok else "FAIL"
        print(f"  [{status}] {msg}")


asyncio.run(main())
