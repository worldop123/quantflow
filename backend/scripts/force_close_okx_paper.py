"""Force close all OKX paper positions and clean DB."""
import asyncio, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType

async def main():
    cm = get_connection_manager()
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader).where(Trader.name == "OKX 模拟盘合约"))
        trader = r.scalar_one_or_none()
        if not trader:
            print("Trader not found")
            return

        # Check exchange positions
        try:
            conn = await cm.get_connection(trader.tenant_id, Exchange.okx, True)
            positions = await conn.adapter.get_positions("okx", TradeType.futures)
            print(f"Exchange positions: {len(positions)}")
            for p in positions:
                print(f"  [{p.symbol}] {p.side} amt={p.amount} pnl={p.unrealized_pnl}")

            # Close all
            for p in positions:
                if abs(p.amount) < 0.0001:
                    continue
                close_side = OrderSide.buy if p.side == "short" else OrderSide.sell
                amt = abs(p.amount)
                print(f"Closing [{p.symbol}] {p.side} amt={amt}")
                try:
                    req = OrderRequest(
                        exchange="okx", symbol=p.symbol, trade_type=TradeType.futures,
                        side=close_side, order_type=OrderType.market, amount=amt,
                        is_testnet=True, reduce_only=False, leverage=20,
                    )
                    resp = await conn.adapter.create_order(req)
                    print(f"  -> {resp.status} filled={resp.filled_amount}")
                except Exception as e:
                    print(f"  -> err: {str(e)[:200]}")
        except Exception as e:
            print(f"Exchange error: {str(e)[:200]}")

        # Mark all DB positions closed
        r2 = await s.execute(select(Position).where(Position.status == PositionStatus.open))
        for p in r2.scalars().all():
            print(f"DB close: [{p.symbol}] {p.side}")
            p.status = PositionStatus.closed
        await s.commit()
        print("Done")

asyncio.run(main())