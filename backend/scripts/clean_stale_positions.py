"""Clean stale real positions in DB."""
import asyncio
import sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader


async def clean():
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        for p in r.scalars().all():
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            t = rt.scalar_one_or_none()
            is_testnet = t.config.get("is_testnet", False) if t and t.config else False
            if not is_testnet:
                print(f"Closing: [{p.symbol}] {p.side} trader={t.name if t else '?'}")
                p.status = PositionStatus.closed

        await s.commit()

        # Verify
        r2 = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        remaining = r2.scalars().all()
        print(f"Remaining open: {len(remaining)}")
        for p in remaining:
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            t = rt.scalar_one_or_none()
            print(f"  [{p.symbol}] {p.side} trader={t.name if t else '?'}")

        print("Done!")


asyncio.run(clean())