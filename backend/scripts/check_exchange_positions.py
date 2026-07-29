"""检查交易所实际持仓"""
import asyncio, sys
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import ApiKey
from sqlalchemy import select
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType

async def main():
    cm = get_connection_manager()
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(ApiKey).where(
            ApiKey.exchange == 'okx', ApiKey.is_testnet == True
        ))
        keys = r.scalars().all()
        for k in keys:
            tid = str(k.tenant_id)
            conn = await cm.get_connection(k.tenant_id, k.exchange, k.is_testnet)
            positions = await conn.adapter.get_positions('okx', TradeType.futures)
            print(f"Tenant {tid[:8]}:")
            for p in positions:
                pnl = float(p.unrealized_pnl or 0)
                print(f"  [{p.symbol}] side={p.side} amt={p.amount} "
                      f"entry={p.entry_price} mark={p.mark_price} pnl={pnl:.4f}")

asyncio.run(main())