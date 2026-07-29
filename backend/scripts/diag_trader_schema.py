import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name='traders' ORDER BY ordinal_position"
        ))
        for row in r.fetchall():
            print(f"{row[0]}: {row[1]}")

        print("\n=== 实盘交易员 ===")
        r2 = await s.execute(text(
            "SELECT id, name, exchange, capital_usd, config->>'is_testnet' as is_testnet, status "
            "FROM traders WHERE status='running'"
        ))
        for row in r2.fetchall():
            print(f"  ID={str(row[0])[:12]}... name={row[1]} exch={row[2]} "
                  f"capital={row[3]} testnet={row[4]} status={row[5]}")

asyncio.run(main())