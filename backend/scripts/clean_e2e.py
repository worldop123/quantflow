"""清理E2E持仓并检查当前持仓"""
import asyncio
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        # Close E2E trader position
        await s.execute(text(
            "UPDATE positions SET status='closed', closed_at=NOW() WHERE trader_id='248976ec-4248-4fd8-9194-3ec05d41b384' AND status='open'"
        ))
        await s.commit()
        print('E2E position cleaned')
        
        # Check remaining positions
        r = await s.execute(text(
            "SELECT symbol, exchange, side, amount, entry_price, unrealized_pnl, trader_id FROM positions WHERE status='open'"
        ))
        for row in r:
            print(f'{row[1]} {row[0]} {row[2]} {row[3]} @{row[4]} uPnL={row[5]} trader={str(row[6])[:8]}...')

asyncio.run(main())