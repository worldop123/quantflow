"""检查真实余额 + 平仓实盘"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, Position, PositionStatus
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType
from sqlalchemy import select

async def main():
    cm = get_connection_manager()
    
    async with AsyncSessionLocal() as s:
        # Check real traders
        r = await s.execute(select(Trader).where(
            Trader.status == 'running',
        ))
        traders = r.scalars().all()
        
        real_traders = []
        for t in traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', False)
            label = 'TESTNET' if is_testnet else 'REAL'
            print(f'\n=== [{label}] {t.exchange.value} {t.name} (id={str(t.id)[:8]}) ===')
            try:
                conn = await cm.get_connection(t.tenant_id, t.exchange, is_testnet=is_testnet)
                adapter = conn.adapter
                
                # Get balance
                bal = await adapter.get_balance(exchange=t.exchange.value, trade_type='futures')
                print(f'  Balance type: {type(bal).__name__}')
                if isinstance(bal, dict):
                    usdt = bal.get('USDT', bal.get('usdt', {}))
                    if isinstance(usdt, dict):
                        free = float(usdt.get('free', 0) or 0)
                        used = float(usdt.get('used', 0) or 0)
                        total = float(usdt.get('total', 0) or 0)
                        print(f'  Balance: free={free:.4f} used={used:.4f} total={total:.4f} USDT')
                    else:
                        print(f'  USDT balance: {usdt}')
                else:
                    print(f'  Balance raw: {str(bal)[:300]}')
                
                # Get positions
                positions = await adapter.get_positions(exchange=t.exchange.value, trade_type='futures')
                open_positions = [p for p in positions if float(p.get('contracts', p.get('amount', 0)) or 0) != 0]
                print(f'  Exchange positions: {len(open_positions)}')
                for p in open_positions:
                    print(f'    {p.get("symbol")} side={p.get("side")} contracts={p.get("contracts", p.get("amount"))} pnl={p.get("unrealizedPnl", p.get("unrealized_pnl"))}')
                
                if not is_testnet:
                    real_traders.append((t, conn, adapter, open_positions))
                await adapter.close()
            except Exception as e:
                print(f'  ERROR: {str(e)[:150]}')
    
    # Close all real positions
    if real_traders:
        print('\n\n=== CLOSING ALL REAL POSITIONS ===')
        for t, conn, adapter, positions in real_traders:
            cfg = t.config or {}
            is_testnet = False
            
            for p in positions:
                symbol = p.get('symbol')
                contracts = abs(float(p.get('contracts', p.get('amount', 0)) or 0))
                side = str(p.get('side', 'long')).lower()
                pos_side = 'long' if side == 'long' else 'short'
                close_side = OrderSide.sell if side == 'long' else OrderSide.buy
                
                if contracts > 0:
                    try:
                        print(f'  Closing {symbol} {side} {contracts} contracts...')
                        req = OrderRequest(
                            exchange=t.exchange.value,
                            symbol=symbol,
                            trade_type=TradeType.futures,
                            side=close_side,
                            order_type=OrderType.market,
                            amount=contracts,
                            position_side=pos_side,
                            reduce_only=True,
                            is_testnet=is_testnet,
                        )
                        result = await adapter.create_order(req)
                        print(f'    OK: id={result.order_id} status={result.status}')
                    except Exception as e:
                        print(f'    FAILED: {str(e)[:150]}')
            await adapter.close()

asyncio.run(main())