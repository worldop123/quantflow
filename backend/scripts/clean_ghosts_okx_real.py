"""清理 OKX 实盘幽灵持仓 (从未在交易所成交)"""
import asyncio, sys, uuid
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus
from sqlalchemy import select, update
from datetime import datetime, timezone

async def main():
    async with AsyncSessionLocal() as s:
        # Delete all open positions for OKX real trader (e5c3fc70)
        # These are ghost positions - orders were rejected by exchange
        tid = uuid.UUID('e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172')
        r = await s.execute(
            select(Position).where(
                Position.status == PositionStatus.open,
                Position.trader_id == tid,
            )
        )
        ghosts = r.scalars().all()
        print(f'Ghost positions: {len(ghosts)}')
        for p in ghosts:
            print(f'  Deleting: {p.symbol} {p.side} amt={p.amount} unrealized={p.unrealized_pnl}')
        
        r = await s.execute(
            update(Position)
            .where(
                Position.status == PositionStatus.open,
                Position.trader_id == tid,
            )
            .values(
                status=PositionStatus.closed,
                closed_at=datetime.now(tz=timezone.utc),
                realized_pnl=0,  # Reset PnL since these never existed
                unrealized_pnl=0,
            )
        )
        await s.commit()
        print(f'\nCleaned {r.rowcount} ghost positions')
        
        # Also clean any other open positions that might be ghosts
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        remaining = r.scalars().all()
        print(f'\nRemaining open positions: {len(remaining)}')
        for p in remaining:
            print(f'  {p.symbol} {p.side} trader={str(p.trader_id)[:8]} ex={p.exchange.value}')

asyncio.run(main())