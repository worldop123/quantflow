"""检查当前状态：持仓、余额"""
import asyncio, sys
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Trader, Position, PositionStatus
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        # 查询持仓
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        positions = r.scalars().all()
        print(f"=== 持仓 ({len(positions)} 个) ===")
        for p in positions:
            print(f"  [{p.symbol}] side={p.side} amt={p.amount} entry={p.entry_price} ex={p.exchange.value} trader={str(p.trader_id)[:8] if p.trader_id else 'None'}")

asyncio.run(main())