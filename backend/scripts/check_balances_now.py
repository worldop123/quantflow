"""检查所有交易账户余额"""
import asyncio, sys
sys.path.insert(0, '/app')

from execution.connection_manager import get_connection_manager
from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select

async def main():
    cm = get_connection_manager()
    
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader).where(Trader.status == 'running'))
        traders = r.scalars().all()
        
        for t in traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', False)
            label = 'TESTNET' if is_testnet else 'REAL'
            try:
                conn = await cm.get_connection(t.tenant_id, t.exchange, is_testnet=is_testnet)
                bal = await conn.adapter.fetch_balance()
                usdt = bal.get('USDT', {})
                free = float(usdt.get('free', 0) or 0)
                used = float(usdt.get('used', 0) or 0)
                total = float(usdt.get('total', 0) or 0)
                print(f'[{label}] {t.exchange.value} {t.name}: free={free:.2f} used={used:.2f} total={total:.2f} USDT')
            except Exception as e:
                print(f'[{label}] {t.exchange.value} {t.name}: ERROR - {str(e)[:120]}')

asyncio.run(main())