"""清理所有持仓"""
import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT p.id, p.symbol, p.side, p.amount, p.status, t.name "
            "FROM positions p JOIN traders t ON p.trader_id=t.id WHERE p.status='open'"
        ))
        for row in r.fetchall():
            print(f"  {row[4]} {row[1]} {row[2]} {row[3]} trader={row[5]}")
        
        r2 = await s.execute(text(
            "UPDATE positions SET status='closed', closed_at=NOW() WHERE status='open'"
        ))
        await s.commit()
        print(f"Closed {r2.rowcount} positions")

asyncio.run(main())