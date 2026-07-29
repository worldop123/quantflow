"""平仓 OKX 模拟盘所有持仓 + 清理孤儿记录。

2026-07-29 v12: 全币种暴力盈利前先清理所有亏损持仓。
"""
from __future__ import annotations

import asyncio
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import (
    Position, PositionStatus, Trader, TraderStatus, Exchange,
)
from execution.order_manager import OrderManager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType

ORDER_MANAGER = OrderManager()


async def close_all():
    async with AsyncSessionLocal() as s:
        # Get all open positions
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        positions = r.scalars().all()
        print(f"Found {len(positions)} open positions")

        closed_count = 0
        orphan_cleaned = 0
        failed_count = 0

        for p in positions:
            # Get trader info
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            trader = rt.scalar_one_or_none()
            tname = trader.name if trader else "ORPHAN"
            is_testnet = trader.config.get("is_testnet", False) if trader and trader.config else None

            # Skip real positions for now
            if is_testnet is False:
                print(f"SKIP (real): [{p.symbol}] {p.side} amt={p.amount} trader={tname}")
                continue

            if trader is None:
                print(f"CLEAN ORPHAN: [{p.symbol}] {p.side} amt={p.amount} -> marking closed")
                p.status = PositionStatus.closed
                orphan_cleaned += 1
                continue

            # Determine close side
            trade_type = TradeType.futures
            close_side = OrderSide.buy if p.side == "short" else OrderSide.sell

            pnl = float(p.unrealized_pnl or 0)
            pnl_flag = "PROFIT" if pnl > 0 else "LOSS"

            print(f"CLOSING [{pnl_flag}]: [{p.symbol}] {p.side} amt={p.amount} entry={p.entry_price} pnl={pnl:.4f} trader={tname}")

            req = OrderRequest(
                exchange=p.exchange,
                symbol=p.symbol,
                trade_type=trade_type,
                side=close_side,
                order_type=OrderType.market,
                amount=float(p.amount),
                is_testnet=bool(is_testnet),
                reduce_only=True,
            )

            try:
                resp = await ORDER_MANAGER.place_order(s, trader.tenant_id, req, trader.id)
                print(f"  -> OK: status={resp.status} filled={resp.filled_amount} avg_price={resp.avg_price}")
                closed_count += 1
            except Exception as e:
                err_str = str(e)[:200]
                print(f"  -> ERROR: {err_str}")

                # Try without reduce_only
                try:
                    req.reduce_only = False
                    resp = await ORDER_MANAGER.place_order(s, trader.tenant_id, req, trader.id)
                    print(f"  -> Retry OK: status={resp.status} filled={resp.filled_amount}")
                    closed_count += 1
                except Exception as e2:
                    err2_str = str(e2)[:200]
                    print(f"  -> RETRY FAILED: {err2_str}")
                    # If position doesn't exist on exchange, mark closed in DB
                    if "don't have any positions" in err2_str.lower() or "no position" in err2_str.lower():
                        print(f"  -> Position not on exchange, marking closed in DB")
                        p.status = PositionStatus.closed
                        closed_count += 1
                    else:
                        failed_count += 1

        await s.commit()
        print(f"\n=== SUMMARY ===")
        print(f"Closed: {closed_count}")
        print(f"Orphans cleaned: {orphan_cleaned}")
        print(f"Failed: {failed_count}")
        print("Done!")


if __name__ == "__main__":
    asyncio.run(close_all())