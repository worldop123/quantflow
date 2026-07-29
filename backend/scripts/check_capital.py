import asyncio, sys, uuid
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        for tid_str in ['73e71cda-f333-4802-9d94-818f4d8d6d84', 'e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172', '69c87d34-8c96-463f-bf9b-2a94c76c0882', '71c3edac-7340-4b93-adbb-2c4e1c416379']:
            tid = uuid.UUID(tid_str)
            r = await s.execute(select(Trader).where(Trader.id == tid))
            t = r.scalar_one_or_none()
            if t:
                cfg = dict(t.config or {})
                print(f'{t.name}: capital={t.capital_usd} status={t.status}')
                print(f'  leverage={cfg.get("leverage")} pos_size={cfg.get("position_size_pct")} max_pos={cfg.get("max_concurrent_positions")}')

asyncio.run(main())