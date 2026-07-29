"""Check position SL/TP details."""
import asyncio, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader

async def check():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Position).where(Position.status == PositionStatus.open))
        positions = r.scalars().all()
        print(f"Open: {len(positions)}")
        total_pnl = 0.0
        for p in positions:
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            t = rt.scalar_one_or_none()
            pnl = float(p.unrealized_pnl or 0)
            total_pnl += pnl
            has_sl = "SL=YES" if p.stop_loss_price else "SL=NO"
            has_tp = "TP=YES" if p.take_profit_price else "TP=NO"
            mode = p.protection_mode or "NONE"
            tname = t.name if t else "ORPHAN"
            print(f"[{p.symbol}] {p.side} amt={p.amount} entry={p.entry_price} pnl={pnl:.4f} {has_sl} {has_tp} mode={mode} trader={tname}")
        print(f"\nTotal PnL: {total_pnl:.4f}")

asyncio.run(check())