"""配置并启动实盘交易员"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, Exchange
from sqlalchemy import select
import uuid

async def main():
    async with AsyncSessionLocal() as s:
        # Find real traders (testnet=False)
        r = await s.execute(
            select(Trader).where(
                Trader.trade_type == 'futures',
            )
        )
        all_traders = r.scalars().all()
        
        print('=== Real Futures Traders ===')
        for t in all_traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', None)
            if is_testnet == False:
                print(f'  [{t.status.value}] {t.name}')
                print(f'    exchange={t.exchange.value if t.exchange else "N/A"}')
                print(f'    config={cfg}')
                print(f'    id={t.id}')
            elif is_testnet == True:
                pass  # skip testnet
            else:
                print(f'  [{t.status.value}] {t.name} (testnet=unknown)')
                print(f'    exchange={t.exchange.value if t.exchange else "N/A"}')
                print(f'    config={cfg}')
        
        print()
        print('=== All Traders ===')
        for t in all_traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', '?')
            ex = t.exchange.value if t.exchange else 'N/A'
            print(f'  [{t.status.value}] {t.name} | {ex} | futures | testnet={is_testnet}')

asyncio.run(main())