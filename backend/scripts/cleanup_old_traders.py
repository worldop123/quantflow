import asyncio, sys
sys.path.insert(0, 'c:/Users/xloin/Music/cc/backend')
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def fix():
    async with AsyncSessionLocal() as s:
        # 查看所有 traders
        r = await s.execute(text("SELECT id, name, tenant_id, exchange, status FROM traders"))
        traders = r.all()
        print(f"=== All traders ({len(traders)}) ===")
        for t in traders:
            print(f"  {t[0]} | {t[1]} | tenant={t[2]} | {t[3]} | {t[4]}")

        # 查看是否有另一个 tenant
        r = await s.execute(text("SELECT DISTINCT tenant_id FROM traders"))
        tids = [row[0] for row in r.all()]
        print(f"\n=== Distinct tenant_ids in traders: {tids} ===")

        # 查看 api_keys 表
        r = await s.execute(text("SELECT COUNT(*) FROM api_keys"))
        print(f"\n=== api_keys count: {r.scalar()} ===")

        # 删除不属于主租户的旧 traders
        main_tenant = "926370cf-8947-4854-b21a-bb59d045e554"
        r = await s.execute(text(f"DELETE FROM traders WHERE tenant_id != '{main_tenant}'"))
        print(f"Deleted {r.rowcount} old traders (wrong tenant)")

        # 删除旧 positions
        r = await s.execute(text("DELETE FROM positions WHERE tenant_id NOT IN (SELECT id FROM tenants)"))
        print(f"Deleted {r.rowcount} orphan positions")

        # 删除旧决策日志
        r = await s.execute(text("DELETE FROM decision_logs WHERE tenant_id NOT IN (SELECT id FROM tenants)"))
        print(f"Deleted {r.rowcount} orphan decision_logs")

        await s.commit()

        # 验证
        r = await s.execute(text("SELECT id, name, tenant_id, exchange, status FROM traders"))
        traders = r.all()
        print(f"\n=== Remaining traders ({len(traders)}) ===")
        for t in traders:
            print(f"  {t[0]} | {t[1]} | tenant={t[2]} | {t[3]} | {t[4]}")

asyncio.run(fix())