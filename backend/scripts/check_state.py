"""检查所有持仓和交易员状态"""
import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def check():
    async with AsyncSessionLocal() as s:
        # Check real positions
        r = await s.execute(text(
            "SELECT COUNT(*) FROM positions WHERE status='open'"
        ))
        print(f"全部开仓: {r.fetchone()[0]}")
        
        # Check all traders
        r = await s.execute(text(
            "SELECT name, status, trade_type, config->>'is_testnet' as tn FROM traders ORDER BY name"
        ))
        for row in r.fetchall():
            print(f"  {row[0]}: status={row[1]}, type={row[2]}, testnet={row[3]}")

asyncio.run(check())