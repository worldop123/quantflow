import asyncio, sys
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader))
        for t in r.scalars().all():
            cfg = t.config or {}
            print(f'{str(t.id)} | {t.name} | {t.exchange.value} | testnet={cfg.get("is_testnet")} | {t.status}')

asyncio.run(main())