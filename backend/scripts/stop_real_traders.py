"""Stop real traders and verify state."""
import asyncio
import sys
sys.path.insert(0, '/app')

from sqlalchemy import select, update
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, Position, PositionStatus


async def stop_real_traders():
    async with AsyncSessionLocal() as s:
        # Get all running traders
        r = await s.execute(
            select(Trader).where(
                Trader.status.in_([TraderStatus.running, TraderStatus.starting])
            )
        )
        traders = r.scalars().all()
        print("=== STOPPING REAL TRADERS ===")
        for t in traders:
            is_testnet = t.config.get("is_testnet", False) if t.config else False
            if is_testnet:
                print(f"  KEEP (testnet): [{t.name}] exchange={t.exchange} capital={t.capital_usd}")
                continue
            print(f"  STOP: [{t.name}] exchange={t.exchange} capital={t.capital_usd}")
            t.status = TraderStatus.paused

        await s.commit()

        # Verify positions
        r2 = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        positions = r2.scalars().all()
        print(f"\n=== REMAINING POSITIONS ({len(positions)}) ===")
        for p in positions:
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            trader = rt.scalar_one_or_none()
            tname = trader.name if trader else "UNKNOWN"
            is_testnet = trader.config.get("is_testnet", False) if trader and trader.config else "?"
            print(f"  [{p.symbol}] {p.side} amt={p.amount} pnl={float(p.unrealized_pnl or 0):.4f} trader={tname} testnet={is_testnet}")

        # Show all traders
        r3 = await s.execute(select(Trader))
        all_traders = r3.scalars().all()
        print(f"\n=== ALL TRADERS ({len(all_traders)}) ===")
        for t in all_traders:
            is_testnet = t.config.get("is_testnet", False) if t.config else False
            print(f"  [{t.name}] exchange={t.exchange} type={t.trade_type} status={t.status} testnet={is_testnet} capital={t.capital_usd}")

        print("\nDone!")


asyncio.run(stop_real_traders())