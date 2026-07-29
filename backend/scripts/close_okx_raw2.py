"""Close OKX position using raw ccxt."""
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
            ex = conn.adapter._ccxt
            positions = await ex.fetch_positions()
            print(f'Raw positions: {len(positions)}')
            for p in positions:
                contracts = p.get('contracts')
                if contracts and float(contracts) > 0:
                    print(f'\n--- Active ---')
                    print(f'symbol: {p.get("symbol")}')
                    print(f'side: {p.get("side")}')
                    print(f'contracts: {contracts}')
                    print(f'entryPrice: {p.get("entryPrice")}')
                    print(f'markPrice: {p.get("markPrice")}')
                    print(f'unrealizedPnl: {p.get("unrealizedPnl")}')
                    print(f'liquidationPrice: {p.get("liquidationPrice")}')
                    print(f'marginMode: {p.get("marginMode")}')
                    print(f'collateral: {p.get("collateral")}')
                    print(f'marginRatio: {p.get("marginRatio")}')
                    
                    # Close using create_order with posSide
                    side_str = p.get('side')  # 'short' or 'long'
                    close_side = 'buy' if side_str == 'short' else 'sell'
                    
                    # OKX双向持仓: posSide must match
                    try:
                        print(f'\nClosing: {close_side} amount={abs(float(contracts))} posSide={side_str} reduceOnly=True')
                        result = await ex.create_order(
                            symbol=p['symbol'],
                            type='market',
                            side=close_side,
                            amount=abs(float(contracts)),
                            params={'reduceOnly': True, 'posSide': side_str}
                        )
                        print(f'SUCCESS: {result}')
                    except Exception as e:
                        print(f'Failed with posSide={side_str}: {str(e)[:300]}')
                        # Try opposite posSide
                        opp_side = 'long' if side_str == 'short' else 'short'
                        try:
                            print(f'Trying posSide={opp_side}...')
                            result = await ex.create_order(
                                symbol=p['symbol'],
                                type='market',
                                side=close_side,
                                amount=abs(float(contracts)),
                                params={'reduceOnly': True, 'posSide': opp_side}
                            )
                            print(f'SUCCESS: {result}')
                        except Exception as e2:
                            print(f'Failed with posSide={opp_side}: {str(e2)[:300]}')
                            # Try net mode (no posSide)
                            try:
                                print(f'Trying net mode (no posSide)...')
                                result = await ex.create_order(
                                    symbol=p['symbol'],
                                    type='market',
                                    side=close_side,
                                    amount=abs(float(contracts)),
                                    params={'reduceOnly': True}
                                )
                                print(f'SUCCESS: {result}')
                            except Exception as e3:
                                print(f'Failed net mode: {str(e3)[:300]}')
        finally:
            await conn.adapter.close()

asyncio.run(main())