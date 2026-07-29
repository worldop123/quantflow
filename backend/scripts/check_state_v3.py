"""检查当前系统状态：交易员、持仓、Instrument 限制"""
import asyncio, sys
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Trader, Position, PositionStatus, Instrument
from sqlalchemy import select

async def check():
    async with AsyncSessionLocal() as s:
        # Check traders
        r = await s.execute(select(Trader).order_by(Trader.name))
        traders = r.scalars().all()
        print('=== TRADERS ===')
        for t in traders:
            cfg = t.config or {}
            tid = str(t.id)[:8]
            tn = getattr(t, 'is_testnet', None)
            print(f'  [{tid}] {t.name}')
            print(f'    status={t.status} exchange={t.exchange} testnet={tn} trade_type={t.trade_type}')
            print(f'    symbols={t.symbols}')
            print(f'    leverage={cfg.get("leverage")} pos_pct={cfg.get("position_size_pct")}')
            print(f'    max_concurrent={cfg.get("max_concurrent_positions")} sl_pct={cfg.get("stop_loss_pct")} tp_pct={cfg.get("take_profit_pct")}')

        # Check open positions
        r = await s.execute(select(Position).where(Position.status == PositionStatus.open))
        positions = r.scalars().all()
        print(f'\n=== OPEN POSITIONS ({len(positions)}) ===')
        total_pnl = 0.0
        for p in positions:
            pnl = float(p.unrealized_pnl or 0)
            total_pnl += pnl
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            t = rt.scalar_one_or_none()
            tname = t.name if t else 'ORPHAN'
            print(f'  [{p.symbol}] {p.side} amt={p.amount} entry={p.entry_price} pnl={pnl:.4f} sl={p.stop_loss_price} tp={p.take_profit_price} trader={tname}')
        print(f'Total unrealized PnL: {total_pnl:.4f} USDT')

        # Check Instrument limits for problematic symbols
        print('\n=== INSTRUMENT LIMITS (sample) ===')
        for sym in ['ACE/USDT:USDT', 'ACH/USDT:USDT', 'AI/USDT:USDT', 'AVAX/USDT:USDT']:
            r = await s.execute(
                select(Instrument).where(
                    Instrument.symbol == sym,
                    Instrument.exchange == 'binance',
                    Instrument.is_testnet == True
                )
            )
            inst = r.scalar_one_or_none()
            if inst:
                limits = inst.limits_json or '{}'
                print(f'  {sym}: limits={limits[:200]}')
            else:
                print(f'  {sym}: NOT FOUND')

asyncio.run(check())