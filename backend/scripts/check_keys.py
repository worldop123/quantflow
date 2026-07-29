"""检查交易所余额和 API key"""
import asyncio
from common.db import AsyncSessionLocal
from common.models import ApiKey
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(ApiKey))
        keys = r.scalars().all()
        for k in keys:
            tid = str(k.tenant_id)
            print(f"[{k.exchange.value}] testnet={k.is_testnet} label={k.label} tenant={tid[:8]}")

asyncio.run(main())