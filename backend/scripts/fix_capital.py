"""修复实盘 capital_usd 与实际余额匹配"""
import asyncio, sys, uuid
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select
from datetime import datetime, timezone

async def main():
    # 实际余额 (从 check_balances.py 获取)
    # Binance 实盘: 2.12 USDT
    # OKX 实盘: 4.55 USDT
    fixes = {
        "73e71cda-f333-4802-9d94-818f4d8d6d84": ("Binance 实盘", 2.12),
        "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172": ("OKX 实盘", 4.55),
    }
    
    async with AsyncSessionLocal() as s:
        for tid_str, (name, new_capital) in fixes.items():
            tid = uuid.UUID(tid_str)
            r = await s.execute(select(Trader).where(Trader.id == tid))
            t = r.scalar_one_or_none()
            if t:
                old_capital = t.capital_usd
                t.capital_usd = new_capital
                t.updated_at = datetime.now(tz=timezone.utc)
                print(f"{name}: capital {old_capital} -> {new_capital} USDT")
                print(f"  Max notional: {new_capital} * 10x = {new_capital * 10} USDT")
                print(f"  Margin per trade: {new_capital} USDT (100% position)")
        
        await s.commit()
        print("\nDone!")

asyncio.run(main())