"""Final real account status."""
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
        total = 0.0
        for name, exc in [('实盘合约AI-OKX-BTC', Exchange.okx), ('实盘合约AI-Binance-BTC', Exchange.binance)]:
            r = await s.execute(select(Trader).where(Trader.name == name))
            t = r.scalar_one_or_none()
            if not t: continue
            try:
                conn = await cm.get_connection(t.tenant_id, exc, is_testnet=False)
                try:
                    bal = await conn.adapter.get_balance(exc.value, TradeType.futures)
                    pos = await conn.adapter.get_positions(exc.value, TradeType.futures)
                    print(f'{name}:')
                    for b in (bal or []):
                        if float(b.total or 0) > 0.001:
                            print(f'  {b.asset}: free={b.free:.6f} used={b.used:.6f} total={b.total:.6f}')
                            if b.asset == 'USDT':
                                total += float(b.total)
                    print(f'  positions: {len(pos) if pos else 0}')
                finally:
                    await conn.adapter.close()
            except Exception as e:
                print(f'{name[0]}: ERROR {str(e)[:200]}')
        print(f'\nTOTAL REAL USDT: {total:.6f}')

asyncio.run(main())