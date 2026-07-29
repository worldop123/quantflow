"""EMERGENCY: stop all real traders, check if liquidated."""
import asyncio, sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType, OrderRequest, OrderSide, OrderType

async def main():
    cm = get_connection_manager()
    async with AsyncSessionLocal() as s:
        # 1. STOP all real traders immediately
        print('=== STOPPING ALL REAL TRADERS ===')
        r = await s.execute(
            select(Trader).where(Trader.name.in_(['实盘合约AI-OKX-BTC', '实盘合约AI-Binance-BTC']))
        )
        for t in r.scalars().all():
            t.status = TraderStatus.stopped
            print(f'  STOPPED: {t.name}')
        await s.commit()

        # 2. Close any remaining real positions
        print()
        print('=== CLOSING ANY REMAINING REAL POSITIONS ===')
        for name, exc in [('实盘合约AI-OKX-BTC', Exchange.okx), ('实盘合约AI-Binance-BTC', Exchange.binance)]:
            r = await s.execute(select(Trader).where(Trader.name == name))
            t = r.scalar_one_or_none()
            if not t: continue
            try:
                conn = await cm.get_connection(t.tenant_id, exc, is_testnet=False)
                try:
                    pos = await conn.adapter.get_positions(exc.value, TradeType.futures)
                    if pos:
                        for p in pos:
                            side = str(p.side).lower()
                            amt = abs(float(p.amount))
                            pos_side = 'long' if side == 'long' else 'short'
                            close_side = OrderSide.sell if side == 'long' else OrderSide.buy
                            req = OrderRequest(
                                exchange=exc.value, symbol=p.symbol, trade_type=TradeType.futures,
                                side=close_side, order_type=OrderType.market, amount=amt,
                                position_side=pos_side, reduce_only=True, is_testnet=False,
                            )
                            print(f'  {name}: closing {p.symbol} {side} pnl={p.unrealized_pnl}...')
                            try:
                                result = await conn.adapter.create_order(req)
                                print(f'    OK: id={result.order_id} status={result.status}')
                            except Exception as e:
                                print(f'    FAILED: {str(e)[:200]}')
                    else:
                        print(f'  {name}: no positions')
                finally:
                    await conn.adapter.close()
            except Exception as e:
                print(f'  {name}: ERROR {str(e)[:200]}')

        # 3. Check final balances
        print()
        print('=== REAL ACCOUNT BALANCES ===')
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
                    usdt = next((b for b in bal if b.asset == 'USDT'), None) if bal else None
                    if usdt:
                        total += float(usdt.total)
                        print(f'  {name}: USDT free={usdt.free:.6f} used={usdt.used:.6f} total={usdt.total:.6f} | {len(pos) if pos else 0} pos')
                    else:
                        print(f'  {name}: no USDT')
                finally:
                    await conn.adapter.close()
            except Exception as e:
                print(f'  {name}: ERROR {str(e)[:200]}')
        print(f'\n  TOTAL REAL USDT LEFT: {total:.6f}')

asyncio.run(main())