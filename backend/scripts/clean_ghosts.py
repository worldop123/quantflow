"""清理幽灵持仓 + 同步DB状态"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType
from sqlalchemy import select
from datetime import datetime, timezone
import uuid

async def main():
    tenant_id = uuid.UUID('288d9d30-affb-48e9-9763-348fe83d40bb')
    cm = get_connection_manager()
    
    # Get exchange positions
    conn = await cm.get_connection(tenant_id, Exchange.okx, True)
    positions = await conn.adapter.get_positions('okx', TradeType.futures)
    exchange_symbols = {p.symbol for p in positions}
    print(f'Exchange positions: {exchange_symbols}')
    
    async with AsyncSessionLocal() as s:
        # Get DB open positions
        r = await s.execute(
            select(Position).where(
                Position.status == PositionStatus.open,
                Position.exchange == Exchange.okx,
            )
        )
        db_positions = r.scalars().all()
        print(f'DB open positions: {len(db_positions)}')
        
        closed_count = 0
        for pos in db_positions:
            if pos.symbol not in exchange_symbols:
                print(f'  CLOSING ghost: {pos.symbol} side={pos.side} amt={pos.amount}')
                pos.status = PositionStatus.closed
                pos.closed_at = datetime.now(tz=timezone.utc)
                pos.close_reason = 'ghost_cleanup: not on exchange'
                closed_count += 1
            else:
                print(f'  KEEP: {pos.symbol} side={pos.side} amt={pos.amount}')
        
        if closed_count > 0:
            await s.commit()
            print(f'')
            print(f'Cleaned up {closed_count} ghost positions')
        else:
            print(f'')
            print(f'No ghost positions to clean')
        
        # Verify
        r2 = await s.execute(
            select(Position).where(
                Position.status == PositionStatus.open,
                Position.exchange == Exchange.okx,
            )
        )
        remaining = r2.scalars().all()
        print(f'')
        print(f'Remaining open positions: {len(remaining)}')
        for pos in remaining:
            print(f'  [{pos.exchange.value}] {pos.symbol} side={pos.side} amt={pos.amount}')

asyncio.run(main())