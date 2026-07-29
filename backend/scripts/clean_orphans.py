"""清理所有孤儿持仓（trader_id 为空的 Position）"""
import asyncio, sys
from datetime import datetime, timezone
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position).where(
                Position.status == PositionStatus.open,
                Position.trader_id.is_(None)
            )
        )
        orphans = r.scalars().all()
        print(f'清理孤儿持仓: {len(orphans)} 个')
        for p in orphans:
            print(f'  [{p.symbol}] {p.side} amt={p.amount} entry={p.entry_price}')
            p.status = PositionStatus.closed
            p.closed_at = datetime.now(tz=timezone.utc)
        await s.commit()
        print('完成')

asyncio.run(main())