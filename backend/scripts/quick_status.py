"""Quick system status check."""
import asyncio, sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType

async def main():
    cm = get_connection_manager()
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader).where(Trader.status == 'running'))
        traders = r.scalars().all()
        print(f'Running traders: {len(traders)}')
        for t in traders:
            cfg = t.config or {}
            label = 'TESTNET' if cfg.get('is_testnet') else 'REAL'
            print(f'  [{label}] {t.name} ({t.exchange}) lev={cfg.get("leverage")}x pos_pct={cfg.get("position_size_pct")}% max={cfg.get("max_concurrent_positions")} micro={cfg.get("micro_profit_threshold_pct")}')
        
        print()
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
                    total = float(usdt.get('total', 0) or 0)
                    pnl = sum(float(p.unrealized_pnl or 0) for p in (pos or []))
                    print(f'[{label}] {name}: {len(pos) if pos else 0} pos, USDT={total:.2f}, PnL={pnl:.4f}')
                    if pos:
                        for p in pos:
                            print(f'  {p.symbol} {p.side} amt={p.amount} pnl={p.unrealized_pnl}')
                finally:
                    await conn.adapter.close()
            except Exception as e:
                print(f'[{label}] {name}: ERROR {str(e)[:120]}')

asyncio.run(main())