import asyncio, sys
sys.path.insert(0, 'c:/Users/xloin/Music/cc/backend')
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def g():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text("SELECT email, hashed_password FROM users LIMIT 1"))
        row = r.first()
        print(f"email={row[0]}")
        print(f"hash_prefix={row[1][:60]}")

asyncio.run(g())