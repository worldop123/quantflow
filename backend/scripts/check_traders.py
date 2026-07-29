"""检查跨租户交易员"""
import asyncio, sys
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader))
        for t in r.scalars().all():
            c = t.config or {}
            tn = str(t.tenant_id)
            print(f"[{t.name}] tenant={tn[:8]} ex={t.exchange.value} "
                  f"st={t.status.value} testnet={c.get('is_testnet',False)}")

asyncio.run(main())