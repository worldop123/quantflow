"""暂停Binance模拟盘，专注OKX模拟盘+实盘"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, Position, PositionStatus
from sqlalchemy import select
from datetime import datetime, timezone

async def main():
    async with AsyncSessionLocal() as s:
        # Pause Binance paper trader
        r = await s.execute(select(Trader).where(Trader.id == '69c87d34-8c96-463f-bf9b-2a94c76c0882'))
        t = r.scalar_one_or_none()
        if t:
            t.status = 'paused'
            t.updated_at = datetime.now(tz=timezone.utc)
            print(f"Paused: {t.name} (Binance testnet balance=0, can't transfer)")
            await s.commit()
        
        # Show current active traders
        r = await s.execute(select(Trader).where(Trader.status == 'running'))
        traders = r.scalars().all()
        print(f"\n=== Active Traders: {len(traders)} ===")
        for t in traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', False)
            label = 'PAPER' if is_testnet else 'REAL'
            print(f"  [{label}] {t.name} ({t.exchange.value})")
        
        # Show open positions
        r = await s.execute(select(Position).where(Position.status == PositionStatus.open))
        positions = r.scalars().all()
        print(f"\n=== Open Positions in DB: {len(positions)} ===")
        for p in positions:
            tid = str(p.trader_id)[:8] if p.trader_id else 'None'
            print(f"  [{p.exchange.value}] {p.symbol} {p.side} amt={p.amount} pnl={p.unrealized_pnl} trader={tid}")

asyncio.run(main())