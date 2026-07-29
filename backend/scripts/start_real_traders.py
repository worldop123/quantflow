"""直接启动实盘交易员"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus
from ai.trader_engine import TraderEngine
from sqlalchemy import select
import uuid

async def main():
    engine = TraderEngine.get_instance()
    
    trader_ids = [
        uuid.UUID('e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172'),  # OKX real
        uuid.UUID('73e71cda-f333-4802-9d94-818f4d8d6d84'),  # Binance real
    ]
    
    for tid in trader_ids:
        async with AsyncSessionLocal() as s:
            r = await s.execute(select(Trader).where(Trader.id == tid))
            trader = r.scalar_one_or_none()
            if not trader:
                print(f'Trader {tid} not found')
                continue
            
            print(f'Starting: {trader.name} ({trader.exchange.value})')
            try:
                await engine.start_trader(tid)
                print(f'  Started successfully!')
            except Exception as e:
                print(f'  Error: {e}')

asyncio.run(main())