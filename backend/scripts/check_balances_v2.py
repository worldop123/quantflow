"""检查余额"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import ApiKey
from execution.connection_manager import get_connection_manager
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(ApiKey))
        keys = r.scalars().all()
        
        cm = get_connection_manager()
        for k in keys:
            try:
                conn = await cm.get_connection(k.tenant_id, k.exchange, k.is_testnet)
                bal = await conn.adapter.fetch_balance()
                usdt = bal.get('USDT', {})
                total = usdt.get('total', 'N/A') if isinstance(usdt, dict) else usdt
                free = usdt.get('free', 'N/A') if isinstance(usdt, dict) else 'N/A'
                used = usdt.get('used', 'N/A') if isinstance(usdt, dict) else 'N/A'
                print(f'[{k.exchange.value}] testnet={k.is_testnet} tenant={str(k.tenant_id)[:8]}')
                print(f'  USDT total={total} free={free} used={used}')
                
                # Also fetch positions
                try:
                    from execution.exchange_adapter import TradeType
                    positions = await conn.adapter.get_positions(k.exchange.value, TradeType.futures)
                    print(f'  Positions: {len(positions)}')
                    for p in positions:
                        print(f'    {p.symbol} side={p.side} amt={p.amount} entry={p.entry_price} '
                              f'mark={p.mark_price} pnl={p.unrealized_pnl} pnl_pct={p.percentage}')
                except Exception as e2:
                    print(f'  Positions error: {e2}')
                print()
            except Exception as e:
                print(f'[{k.exchange.value}] testnet={k.is_testnet} tenant={str(k.tenant_id)[:8]}')
                print(f'  Error: {e}')
                print()

asyncio.run(main())