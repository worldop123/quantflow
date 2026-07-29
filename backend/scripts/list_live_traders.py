"""列出实盘交易员(用于重启)。"""
import asyncio
from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader


async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader))
        cols = [c.name for c in Trader.__table__.columns]
        print("Trader cols:", cols)
        print()
        print(f"{'id':<38} {'name':<24} {'cfg_keys'}")
        for t in r.scalars():
            cfg = t.config or {}
            tn = cfg.get("is_testnet", False)
            ex = cfg.get("exchange", "?")
            lev = cfg.get("leverage", "?")
            pos = cfg.get("position_size_pct", "?")
            status = getattr(t, "status", "?")
            print(f"{str(t.id):<38} {(t.name or ''):<24} ex={ex} tn={tn} status={status} lev={lev} pos%={pos}")

asyncio.run(main())
