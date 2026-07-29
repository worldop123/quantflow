import asyncio, sys
sys.path.insert(0, 'c:/Users/xloin/Music/cc/backend')
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def check():
    async with AsyncSessionLocal() as s:
        # Check tenants columns
        r = await s.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'tenants' ORDER BY ordinal_position"
        ))
        print("=== tenants columns ===")
        for row in r:
            print(f"  {row[0]}")

        r = await s.execute(text("SELECT * FROM tenants"))
        tenants = r.all()
        print(f"\n=== tenants ({len(tenants)}) ===")
        for t in tenants:
            print(f"  {t}")

        r = await s.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'users' ORDER BY ordinal_position"
        ))
        print("\n=== users columns ===")
        for row in r:
            print(f"  {row[0]}")

        r = await s.execute(text("SELECT id, email, tenant_id FROM users"))
        users = r.all()
        print(f"\n=== users ({len(users)}) ===")
        for u in users:
            print(f"  {u[0]} | {u[1]} | tenant_id={u[2]}")

        r = await s.execute(text("SELECT id, name, tenant_id FROM traders"))
        traders = r.all()
        print(f"\n=== traders ({len(traders)}) ===")
        for t in traders:
            print(f"  {t[0]} | {t[1]} | tenant={t[2]}")

asyncio.run(check())