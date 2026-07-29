"""检查余额"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import ApiKey
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(ApiKey))
        keys = r.scalars().all()
        
        cm = get_connection_manager()
        for k in keys:
            try:
                conn = await cm.get_connection(k.tenant_id, k.exchange, k.is_testnet)
                # Try to get balance via ccxt directly
                try:
                    # Use ccxt fetch_balance
                    exchange = conn.adapter._exchange
                    bal = await exchange.fetch_balance()
                    usdt = bal.get('USDT', {})
                    total = usdt.get('total', 'N/A') if isinstance(usdt, dict) else usdt
                    free = usdt.get('free', 'N/A') if isinstance(usdt, dict) else 'N/A'
                    used = usdt.get('used', 'N/A') if isinstance(usdt, dict) else 'N/A'
                    print(f'[{k.exchange.value}] testnet={k.is_testnet} tenant={str(k.tenant_id)[:8]}')
                    print(f'  USDT total={total} free={free} used={used}')
                except Exception as e1:
                    print(f'[{k.exchange.value}] testnet={k.is_testnet} tenant={str(k.tenant_id)[:8]}')
                    print(f'  Balance error: {e1}')
                
                # Fetch positions
                try:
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
                print(f'  Connection error: {e}')
                print()

asyncio.run(main())