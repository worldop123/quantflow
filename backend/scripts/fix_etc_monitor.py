"""修复ETC跨租户监控：将ETC持仓关联到正确的交易员"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader, Exchange, TraderTradeType
from sqlalchemy import select
from datetime import datetime, timezone
from decimal import Decimal
import uuid

async def main():
    async with AsyncSessionLocal() as s:
        # Check if ETC position exists in DB
        r = await s.execute(
            select(Position).where(
                Position.symbol == 'ETC/USDT:USDT',
                Position.status == PositionStatus.open,
            )
        )
        pos = r.scalars().all()
        print(f"ETC positions in DB: {len(pos)}")
        for p in pos:
            print(f"  id={str(p.id)[:8]} trader={p.trader_id} exchange={p.exchange} tenant={p.tenant_id} pnl={p.unrealized_pnl}")
        
        if not pos:
            trader_id = uuid.UUID('71c3edac-7340-4b93-adbb-2c4e1c416379')
            r = await s.execute(select(Trader).where(Trader.id == trader_id))
            trader = r.scalar_one_or_none()
            if trader:
                print(f"\nCreating ETC position for trader: {trader.name}")
                new_pos = Position(
                    tenant_id=trader.tenant_id,
                    trader_id=trader_id,
                    exchange=Exchange.okx,
                    symbol='ETC/USDT:USDT',
                    trade_type=TraderTradeType.futures,
                    side='short',
                    amount=Decimal('600.33'),
                    entry_price=Decimal('6.661386060999783'),
                    current_price=Decimal('6.66'),
                    unrealized_pnl=Decimal('8.32'),
                    realized_pnl=Decimal('0'),
                    leverage=20,
                    status=PositionStatus.open,
                    opened_at=datetime.now(tz=timezone.utc),
                )
                s.add(new_pos)
                await s.commit()
                print(f"  Created! id={str(new_pos.id)[:8]}")
                print(f"  LocalStopMonitor will pick it up on next reload")
        else:
            print("\nETC already in DB")

asyncio.run(main())