"""Force close remaining OKX real position."""
import asyncio, sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType, OrderRequest, OrderSide, OrderType

async def main():
    cm = get_connection_manager()
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader).where(Trader.name == '实盘合约AI-OKX-BTC'))
        t = r.scalar_one_or_none()
        if not t:
            print('trader not found')
            return
        
        conn = await cm.get_connection(t.tenant_id, Exchange.okx, is_testnet=False)
        try:
            # Get all positions
            pos = await conn.adapter.get_positions('okx', TradeType.futures)
            print(f'OKX real positions: {len(pos) if pos else 0}')
            if not pos:
                print('No positions to close')
                return
            
            for p in pos:
                print(f'  {p.symbol} side={p.side} amt={p.amount} pnl={p.unrealized_pnl} margin={p.margin}')
                side = str(p.side).lower()
                amt = abs(float(p.amount))
                
                # Try both directions to force close
                for close_side_str in [('sell' if side == 'long' else 'buy'), ('buy' if side == 'long' else 'sell')]:
                    pos_side = 'long' if side == 'long' else 'short'
                    close_side = OrderSide(close_side_str)
                    req = OrderRequest(
                        exchange='okx', symbol=p.symbol, trade_type=TradeType.futures,
                        side=close_side, order_type=OrderType.market, amount=amt,
                        position_side=pos_side, reduce_only=True, is_testnet=False,
                    )
                    print(f'    Trying {close_side_str} reduce_only...')
                    try:
                        result = await conn.adapter.create_order(req)
                        print(f'    OK: id={result.order_id} status={result.status}')
                        break
                    except Exception as e:
                        err = str(e)[:200]
                        print(f'    FAILED: {err}')
                        if 'reduce' in err.lower() or 'position' in err.lower():
                            # Try without reduce_only
                            req2 = OrderRequest(
                                exchange='okx', symbol=p.symbol, trade_type=TradeType.futures,
                                side=close_side, order_type=OrderType.market, amount=amt,
                                position_side=pos_side, reduce_only=False, is_testnet=False,
                            )
                            print(f'    Trying {close_side_str} WITHOUT reduce_only...')
                            try:
                                result2 = await conn.adapter.create_order(req2)
                                print(f'    OK: id={result2.order_id} status={result2.status}')
                                break
                            except Exception as e2:
                                print(f'    FAILED2: {str(e2)[:200]}')
            
            # Re-check
            pos2 = await conn.adapter.get_positions('okx', TradeType.futures)
            bal = await conn.adapter.get_balance('okx', TradeType.futures)
            usdt = next((b for b in bal if b.asset == 'USDT'), None) if bal else None
            print(f'\nAfter: {len(pos2) if pos2 else 0} positions')
            if usdt:
                print(f'USDT: free={usdt.free:.6f} used={usdt.used:.6f} total={usdt.total:.6f}')
        finally:
            await conn.adapter.close()

asyncio.run(main())