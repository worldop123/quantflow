"""查看持仓详情"""
import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def check():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT p.symbol, p.side, p.amount, p.entry_price, p.unrealized_pnl, t.name "
            "FROM positions p JOIN traders t ON p.trader_id=t.id WHERE p.status='open'"
        ))
        for row in r.fetchall():
            print(f"  {row[0]} {row[1]} {row[2]}张 entry={row[3]} pnl={row[4]} trader={row[5]}")

asyncio.run(check())