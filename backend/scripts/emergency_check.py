"""Emergency check: real account balances and positions."""
import asyncio, sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType

async def main():
    cm = get_connection_manager()
    async with AsyncSessionLocal() as s:
        for name, exc, is_testnet in [
            ('实盘合约AI-OKX-BTC', Exchange.okx, False),
            ('实盘合约AI-Binance-BTC', Exchange.binance, False),
            ('OKX 模拟盘合约', Exchange.okx, True),
            ('Binance 模拟盘合约', Exchange.binance, True),
        ]:
            r = await s.execute(select(Trader).where(Trader.name == name))
            t = r.scalar_one_or_none()
            if not t: continue
            label = 'REAL' if not is_testnet else 'TESTNET'
            try:
                conn = await cm.get_connection(t.tenant_id, exc, is_testnet=is_testnet)
                try:
                    pos = await conn.adapter.get_positions(exc.value, TradeType.futures)
                    bal = await conn.adapter.get_balance(exc.value, TradeType.futures)
                    usdt = bal.get('USDT', {}) if bal else {}
                    free = float(usdt.get('free', 0) or 0)
                    used = float(usdt.get('used', 0) or 0)
                    total = float(usdt.get('total', 0) or 0)
                    pnl = sum(float(p.unrealized_pnl or 0) for p in (pos or []))
                    margin = sum(float(p.margin or 0) for p in (pos or []))
                    print(f'[{label}] {name}: USDT free={free:.4f} used={used:.4f} total={total:.4f} | {len(pos) if pos else 0} pos PnL={pnl:.4f} margin={margin:.4f}')
                    if pos:
                        for p in pos:
                            print(f'  {p.symbol} {p.side} amt={p.amount} entry={p.entry_price} mark={p.mark_price} pnl={p.unrealized_pnl} margin={p.margin} liq={p.liquidation_price}')
                finally:
                    await conn.adapter.close()
            except Exception as e:
                print(f'[{label}] {name}: ERROR {str(e)[:200]}')

asyncio.run(main())