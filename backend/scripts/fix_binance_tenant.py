"""Fix Binance spot trader tenant_id"""
import asyncio, sys, json, uuid
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        # Find tenants and their API keys
        r = await s.execute(text("SELECT id FROM tenants ORDER BY created_at"))
        tenants = [row[0] for row in r.all()]
        print(f"Tenants: {len(tenants)}")
        for tid in tenants:
            r2 = await s.execute(text(
                "SELECT COUNT(*) FROM api_keys WHERE tenant_id = :tid AND is_testnet = true"
            ), {"tid": tid})
            api_count = r2.scalar()
            r3 = await s.execute(text(
                "SELECT COUNT(*) FROM traders WHERE tenant_id = :tid AND config->>'is_testnet' = 'true'"
            ), {"tid": tid})
            trader_count = r3.scalar()
            print(f"  {tid}: {api_count} testnet API keys, {trader_count} paper traders")
        
        # Find the correct tenant (one with OKX paper trader)
        r4 = await s.execute(text(
            "SELECT DISTINCT tenant_id FROM traders WHERE name = 'OKX 模拟盘合约'"
        ))
        okx_tenant = r4.first()
        if okx_tenant:
            correct_tid = okx_tenant[0]
            print(f"\nCorrect tenant (from OKX trader): {correct_tid}")
            
            # Get current Binance spot trader
            r5 = await s.execute(text(
                "SELECT id, tenant_id, name FROM traders WHERE name = 'Binance 模拟盘现货'"
            ))
            bt = r5.first()
            if bt:
                old_tid = bt[1]
                if str(old_tid) != str(correct_tid):
                    print(f"Fixing: {old_tid} → {correct_tid}")
                    await s.execute(text(
                        "UPDATE traders SET tenant_id = :new_tid, updated_at = NOW() WHERE id = :id"
                    ), {"new_tid": correct_tid, "id": bt[0]})
                    await s.commit()
                    print(f"✅ Fixed! Restart backend to apply.")
                else:
                    print("Already correct!")
            else:
                print("Binance spot trader not found!")
        else:
            print("OKX trader not found!")

asyncio.run(main())