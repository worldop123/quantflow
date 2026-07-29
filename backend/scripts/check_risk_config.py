import asyncio,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select
async def m():
    async with AsyncSessionLocal() as s:
        for tid in ["71c3edac-7340-4b93-adbb-2c4e1c416379","69c87d34-8c96-463f-bf9b-2a94c76c0882"]:
            r=await s.execute(select(Trader).where(Trader.id==tid))
            t=r.scalars().first()
            print(f"{t.name}: skip_risk_review={t.config.get('skip_risk_review')} enabled_roles={t.config.get('enabled_roles')}")
asyncio.run(m())