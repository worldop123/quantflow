import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        await s.execute(text(
            "UPDATE traders SET capital_usd=13.98 WHERE id='e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172'"
        ))
        await s.commit()
        print('✅ OKX capital updated to 13.98')

        r = await s.execute(text(
            "SELECT id, trader_id, symbol, side, amount, entry_price, unrealized_pnl, status "
            "FROM positions WHERE status='open'"
        ))
        for row in r.fetchall():
            print(f'POS: trader={str(row[1])[:12]}... sym={row[2]} side={row[3]} '
                  f'amt={row[4]} entry={row[5]} upnl={row[6]}')

asyncio.run(main())