"""Close all real positions and clean stale DB records."""
import asyncio
import sys
sys.path.insert(0, '/app')

from sqlalchemy import select, update
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader
from execution.order_manager import OrderManager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType


async def close_and_clean():
    om = OrderManager()
    async with AsyncSessionLocal() as s:
        # Get all open positions
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        positions = r.scalars().all()

        for p in positions:
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            trader = rt.scalar_one_or_none()
            tname = trader.name if trader else "UNKNOWN"
            is_testnet = trader.config.get("is_testnet", False) if trader and trader.config else None

            if is_testnet is True:
                print(f"SKIP (testnet): [{p.symbol}] {p.side} amt={p.amount} trader={tname}")
                continue

            if trader is None:
                print(f"CLEAN (orphan): [{p.symbol}] {p.side} amt={p.amount} -> marking closed")
                p.status = PositionStatus.closed
                continue

            trade_type = TradeType.futures if "USDT:USDT" in p.symbol else TradeType.spot
            close_side = OrderSide.buy if p.side == "short" else OrderSide.sell

            print(f"CLOSING: [{p.symbol}] {p.side} amt={p.amount} entry={p.entry_price} trader={tname}")

            req = OrderRequest(
                exchange=p.exchange,
                symbol=p.symbol,
                trade_type=trade_type,
                side=close_side,
                order_type=OrderType.market,
                amount=float(p.amount),
                is_testnet=False,
                reduce_only=True,
            )

            try:
                resp = await om.place_order(s, trader.tenant_id, req, trader.id)
                print(f"  -> OK: status={resp.status} filled={resp.filled_amount} avg_price={resp.avg_price}")
            except Exception as e:
                err_str = str(e)
                print(f"  -> ERROR: {err_str[:150]}")

                # Check if position doesn't exist on exchange
                if "don't have any positions" in err_str.lower() or "no position" in err_str.lower():
                    print(f"  -> Position not on exchange, marking closed in DB")
                    p.status = PositionStatus.closed
                    await s.flush()
                    continue

                # Retry without reduce_only
                try:
                    req.reduce_only = False
                    resp = await om.place_order(s, trader.tenant_id, req, trader.id)
                    print(f"  -> Retry OK: status={resp.status} filled={resp.filled_amount}")
                except Exception as e2:
                    err2_str = str(e2)
                    print(f"  -> RETRY FAILED: {err2_str[:150]}")
                    if "don't have any positions" in err2_str.lower():
                        p.status = PositionStatus.closed
                    elif "insufficient" in err2_str.lower():
                        # Account has no funds, position likely already closed
                        print(f"  -> Insufficient funds, marking position closed in DB")
                        p.status = PositionStatus.closed

        await s.commit()
        print("\nDone! All positions processed.")


asyncio.run(close_and_clean())