"""检查挂单和持仓详情"""
import asyncio, sys
sys.path.insert(0, '/app')

from execution.connection_manager import get_connection_manager
from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select

async def main():
    cm = get_connection_manager()
    
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader).where(Trader.status == 'running'))
        traders = r.scalars().all()
        
        for t in traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', False)
            label = 'TESTNET' if is_testnet else 'REAL'
            
            try:
                conn = await cm.get_connection(t.tenant_id, t.exchange, is_testnet=is_testnet)
                adapter = conn.adapter
                
                print(f'\n=== [{label}] {t.exchange.value} {t.name} ===')
                
                # Open orders
                try:
                    orders = await adapter.get_open_orders(exchange=t.exchange.value, trade_type='futures')
                    print(f'Open orders: {len(orders) if orders else 0}')
                    if orders:
                        for o in orders:
                            print(f'  {o}')
                except Exception as e:
                    print(f'Open orders error: {e}')
                
                # Positions raw
                try:
                    positions = await adapter.get_positions(exchange=t.exchange.value, trade_type='futures')
                    print(f'Positions type: {type(positions).__name__}')
                    if positions:
                        for i, p in enumerate(positions[:5]):
                            if hasattr(p, '__dict__'):
                                print(f'  [{i}] {vars(p)}')
                            else:
                                print(f'  [{i}] {p}')
                except Exception as e:
                    print(f'Positions error: {e}')
                
                await adapter.close()
            except Exception as e:
                print(f'ERROR: {str(e)[:150]}')

asyncio.run(main())