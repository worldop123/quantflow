"""Quick state check."""
import asyncio, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader

async def check():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Position).where(Position.status == PositionStatus.open))
        positions = r.scalars().all()
        print(f"Open positions: {len(positions)}")
        for p in positions:
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            t = rt.scalar_one_or_none()
            print(f"  [{p.symbol}] {p.side} amt={p.amount} trader={t.name if t else 'ORPHAN'}")

        if len(positions) == 0:
            print("ALL CLEAN!")

        r2 = await s.execute(select(Trader).where(Trader.name.in_(["OKX 模拟盘合约", "Binance 模拟盘合约"])))
        for t in r2.scalars().all():
            print(f"Trader: {t.name} status={t.status}")

asyncio.run(check())