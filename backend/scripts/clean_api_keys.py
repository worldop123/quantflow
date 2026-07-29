import asyncio, sys
sys.path.insert(0, 'c:/Users/xloin/Music/cc/backend')
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def clean():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text("DELETE FROM api_keys"))
        print(f"Deleted {r.rowcount} api_keys")
        await s.commit()

asyncio.run(clean())