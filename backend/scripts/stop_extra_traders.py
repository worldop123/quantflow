"""v18 修复：只保留核心交易员运行，停止多余交易员"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select
from datetime import datetime, timezone

# 核心交易员：只保留这4个
CORE_TRADER_IDS = {
    '71c3edac-7340-4b93-adbb-2c4e1c416379',  # OKX 模拟盘合约
    '69c87d34-8c96-463f-bf9b-2a94c76c0882',  # Binance 模拟盘合约
    'e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172',  # 实盘合约AI-OKX-BTC
    '73e71cda-f333-4802-9d94-818f4d8d6d84',  # 实盘合约AI-Binance-BTC
}

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader))
        traders = r.scalars().all()
        
        stopped = 0
        running = 0
        
        for t in traders:
            tid = str(t.id)
            if tid in CORE_TRADER_IDS:
                t.status = 'running'
                t.updated_at = datetime.now(tz=timezone.utc)
                cfg = t.config or {}
                print(f"  [KEEP RUNNING] {t.name} ({tid[:8]}) exchange={t.exchange.value} testnet={cfg.get('is_testnet')}")
                running += 1
            else:
                t.status = 'stopped'
                t.updated_at = datetime.now(tz=timezone.utc)
                print(f"  [STOP] {t.name} ({tid[:8]})")
                stopped += 1
        
        await s.commit()
        print(f"\nRunning: {running}, Stopped: {stopped}")

asyncio.run(main())