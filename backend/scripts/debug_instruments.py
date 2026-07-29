"""检查 Instrument 表中 MOG 和 RATS 的记录。"""
import asyncio
from common.db import AsyncSessionLocal
from common.models import Instrument
from sqlalchemy import select


async def check():
    async with AsyncSessionLocal() as s:
        for term in ["MOG", "RATS", "BONK"]:
            q = select(Instrument).where(
                Instrument.base.ilike(f"%{term}%"),
                Instrument.exchange == "binance",
            )
            rows = (await s.execute(q)).scalars().all()
            for r in rows:
                print(f"base={r.base} symbol={r.symbol} market={r.market_type} active={r.is_active}")
            if not rows:
                print(f"No records for {term}")


asyncio.run(check())
