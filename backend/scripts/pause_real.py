import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "UPDATE traders SET status='paused' WHERE config->>'is_testnet' = 'false' AND status = 'running'"
        ))
        await s.commit()
        print(f"Paused {r.rowcount} real traders")

asyncio.run(main())