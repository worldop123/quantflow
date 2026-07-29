"""Check Binance spot balance and convert if needed"""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from sqlalchemy import text
from execution.connection_manager import get_connection_manager
from common.models import Exchange

async def main():
    cm = get_connection_manager()
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT DISTINCT tenant_id FROM traders "
            "WHERE config->>'is_testnet' = 'true' AND status = 'running'"
        ))
        tid = r.first()[0]
    
    print(f"租户: {tid}")
    
    conn = await cm.get_connection(tid, Exchange.binance, is_testnet=True)
    bal_spot = await conn.adapter.get_balance('binance', 'spot')
    print(f'Binance Spot: {bal_spot}')
    bal_fut = await conn.adapter.get_balance('binance', 'futures')
    print(f'Binance Futures: {bal_fut}')
    
    await conn.adapter._ccxt.close()

asyncio.run(main())