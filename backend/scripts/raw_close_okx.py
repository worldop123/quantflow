"""Check raw OKX position and close it."""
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
        r = await s.execute(select(Trader).where(Trader.name == '实盘合约AI-OKX-BTC'))
        t = r.scalar_one_or_none()
        conn = await cm.get_connection(t.tenant_id, Exchange.okx, is_testnet=False)
        try:
            ex = conn.adapter._exchange
            # Get raw positions
            positions = await ex.fetch_positions()
            print(f'Raw positions count: {len(positions)}')
            for p in positions:
                if p.get('contracts') and float(p.get('contracts', 0)) > 0:
                    print(f'\n--- Active position ---')
                    print(f'symbol: {p.get("symbol")}')
                    print(f'side: {p.get("side")}')
                    print(f'contracts: {p.get("contracts")}')
                    print(f'entryPrice: {p.get("entryPrice")}')
                    print(f'markPrice: {p.get("markPrice")}')
                    print(f'unrealizedPnl: {p.get("unrealizedPnl")}')
                    print(f'liquidationPrice: {p.get("liquidationPrice")}')
                    print(f'marginMode: {p.get("marginMode")}')
                    print(f'collateral: {p.get("collateral")}')
                    print(f'marginRatio: {p.get("marginRatio")}')
                    
                    # Try to close using ccxt close_position
                    try:
                        print(f'\nAttempting close_position...')
                        result = await ex.close_position(p['symbol'], side=p['side'])
                        print(f'close_position result: {result}')
                    except Exception as e:
                        print(f'close_position failed: {str(e)[:300]}')
                        # Try manual market order
                        close_side = 'buy' if p['side'] == 'short' else 'sell'
                        pos_side = p['side']  # 'short' or 'long'
                        try:
                            print(f'Trying market {close_side} posSide={pos_side} reduceOnly...')
                            result = await ex.create_order(
                                symbol=p['symbol'],
                                type='market',
                                side=close_side,
                                amount=abs(float(p['contracts'])),
                                params={'reduceOnly': True, 'posSide': pos_side}
                            )
                            print(f'result: {result}')
                        except Exception as e2:
                            print(f'manual close failed: {str(e2)[:300]}')
        finally:
            await conn.adapter.close()

asyncio.run(main())