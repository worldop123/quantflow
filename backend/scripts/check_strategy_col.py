import asyncio, sys
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Trader).where(Trader.trade_type == 'futures')
        )
        for t in r.scalars().all():
            cfg = t.config or {}
            cfg_sp = cfg.get('strategy_plugin', 'N/A')
            print(f'{t.name}: col_strategy_plugin={t.strategy_plugin} cfg_strategy_plugin={cfg_sp} status={t.status.value}')

asyncio.run(main())