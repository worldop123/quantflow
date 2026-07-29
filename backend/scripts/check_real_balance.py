"""检查实盘账户余额和保证金"""
import asyncio, sys
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader
from sqlalchemy import select

async def check():
    async with AsyncSessionLocal() as s:
        # Check real traders
        r = await s.execute(
            select(Trader).where(
                Trader.status == 'running',
                Trader.trade_type == 'futures'
            )
        )
        traders = r.scalars().all()
        print('=== RUNNING FUTURES TRADERS ===')
        for t in traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', True)
            tag = 'REAL' if not is_testnet else 'PAPER'
            print(f'  [{tag}] {t.name} exchange={t.exchange} leverage={cfg.get("leverage")} pos_pct={cfg.get("position_size_pct")}')

        # Check real positions
        r = await s.execute(select(Position).where(Position.status == PositionStatus.open))
        all_positions = r.scalars().all()
        print(f'\n=== ALL OPEN POSITIONS ({len(all_positions)}) ===')
        
        real_pnl = 0.0
        paper_pnl = 0.0
        
        for p in all_positions:
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            t = rt.scalar_one_or_none()
            cfg = t.config if t else {}
            is_testnet = cfg.get('is_testnet', True) if t else True
            tag = 'REAL' if not is_testnet else 'PAPER'
            pnl = float(p.unrealized_pnl or 0)
            tname = t.name if t else 'ORPHAN'
            
            if not is_testnet:
                real_pnl += pnl
            else:
                paper_pnl += pnl
                
            print(f'  [{tag}] [{p.symbol}] {p.side} amt={p.amount} entry={p.entry_price} pnl={pnl:.4f} sl={p.stop_loss_price} tp={p.take_profit_price} trader={tname}')
        
        print(f'\nReal PnL: {real_pnl:.4f} USDT')
        print(f'Paper PnL: {paper_pnl:.4f} USDT')

asyncio.run(check())