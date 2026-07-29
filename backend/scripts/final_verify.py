"""Final system verification."""
import asyncio, sys
sys.path.insert(0, '/app')

from sqlalchemy import select, func
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType

async def main():
    cm = get_connection_manager()
    async with AsyncSessionLocal() as s:
        print('=' * 60)
        print('=== FINAL SYSTEM VERIFICATION ===')
        print()
        
        # 1. Exchange positions
        print('--- Exchange Positions ---')
        total_pnl = 0.0
        for name, exc, is_testnet in [
            ('OKX 模拟盘合约', Exchange.okx, True),
            ('Binance 模拟盘合约', Exchange.binance, True),
            ('实盘合约AI-OKX-BTC', Exchange.okx, False),
            ('实盘合约AI-Binance-BTC', Exchange.binance, False),
        ]:
            r = await s.execute(select(Trader).where(Trader.name == name))
            t = r.scalar_one_or_none()
            if not t: continue
            label = 'TESTNET' if is_testnet else 'REAL'
            try:
                conn = await cm.get_connection(t.tenant_id, exc, is_testnet=is_testnet)
                try:
                    pos = await conn.adapter.get_positions(exc.value, TradeType.futures)
                    bal = await conn.adapter.get_balance(exc.value)
                    usdt = bal.get('USDT', {}) if bal else {}
                    total_usdt = float(usdt.get('total', 0) or 0)
                    pnl = sum(float(p.unrealized_pnl or 0) for p in (pos or []))
                    total_pnl += pnl
                    equity = total_usdt + pnl
                    print(f'[{label}] {name}: {len(pos) if pos else 0} pos, USDT={total_usdt:.2f}, PnL={pnl:.2f}, Equity={equity:.2f}')
                    if pos:
                        for p in pos:
                            print(f'  {p.symbol} {p.side} amt={p.amount} pnl={p.unrealized_pnl}')
                finally:
                    await conn.adapter.close()
            except Exception as e:
                print(f'[{label}] {name}: ERROR {str(e)[:120]}')
        
        print(f'\nTotal PnL: {total_pnl:.2f}')
        
        # 2. DB positions
        print()
        print('--- DB Open Positions ---')
        r = await s.execute(select(Position).where(Position.status == PositionStatus.open))
        db_pos = r.scalars().all()
        print(f'Count: {len(db_pos)}')
        for p in db_pos:
            r2 = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            t = r2.scalar_one_or_none()
            cfg = t.config if t else {}
            label = 'TESTNET' if cfg.get('is_testnet') else 'REAL'
            tname = t.name if t else 'NONE'
            print(f'  [{label}] {p.exchange} {p.symbol} {p.side} pnl={p.unrealized_pnl} trader={tname}')
        
        # 3. All-time realized PnL
        print()
        r = await s.execute(select(func.sum(Position.realized_pnl)).where(Position.status == PositionStatus.closed))
        all_time = r.scalar() or 0
        print(f'All-time realized PnL: {all_time}')
        
        # 4. Running traders
        print()
        r = await s.execute(select(Trader).where(Trader.status == 'running'))
        running = r.scalars().all()
        print(f'Running traders: {len(running)}')
        for t in running:
            cfg = t.config or {}
            print(f'  {t.name} ({t.exchange}) testnet={cfg.get("is_testnet")} lev={cfg.get("leverage")}x pos={cfg.get("position_size_pct")}% max={cfg.get("max_concurrent_positions")} micro={cfg.get("micro_profit_threshold_pct")}')

asyncio.run(main())