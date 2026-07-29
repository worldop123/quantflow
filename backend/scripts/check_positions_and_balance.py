"""检查所有实盘仓位和余额"""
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
                
                # Balance
                bal = await adapter.get_balance(exchange=t.exchange.value, trade_type='futures')
                usdt = next((b for b in bal if b.asset == 'USDT'), None)
                if usdt:
                    print(f'[{label}] {t.exchange.value} {t.name}: free={float(usdt.free):.4f} used={float(usdt.used):.4f} total={float(usdt.total):.4f} USDT')
                
                # Positions
                positions = await adapter.get_positions(exchange=t.exchange.value, trade_type='futures')
                open_pos = [p for p in positions if hasattr(p, 'contracts') and float(p.contracts or 0) != 0]
                if not open_pos:
                    # Try dict format
                    open_pos = [p for p in positions if isinstance(p, dict) and float(p.get('contracts', 0) or 0) != 0]
                
                if open_pos:
                    print(f'  Positions ({len(open_pos)}):')
                    for p in open_pos:
                        if hasattr(p, 'symbol'):
                            sym = p.symbol
                            side = p.side
                            contracts = p.contracts
                            pnl = getattr(p, 'unrealized_pnl', getattr(p, 'unrealizedPnl', 0))
                        else:
                            sym = p.get('symbol')
                            side = p.get('side')
                            contracts = p.get('contracts')
                            pnl = p.get('unrealizedPnl', p.get('unrealized_pnl', 0))
                        print(f'    {sym} {side} contracts={contracts} pnl={pnl}')
                else:
                    print(f'  No open positions')
                
                await adapter.close()
            except Exception as e:
                print(f'[{label}] {t.exchange.value} {t.name}: ERROR - {str(e)[:150]}')

asyncio.run(main())