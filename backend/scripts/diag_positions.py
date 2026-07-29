import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name='positions' ORDER BY ordinal_position"
        ))
        for row in r.fetchall():
            print(f"{row[0]}: {row[1]}")

        print("\n=== 实盘持仓 ===")
        r2 = await s.execute(text(
            "SELECT id, trader_id, symbol, side, amount, entry_price, status "
            "FROM positions WHERE status='open'"
        ))
        rows = r2.fetchall()
        for row in rows:
            print(f"  POS={str(row[0])[:12]}... trader={str(row[1])[:12]}... "
                  f"sym={row[2]} side={row[3]} amt={row[4]} entry={row[5]} status={row[6]}")

asyncio.run(main())