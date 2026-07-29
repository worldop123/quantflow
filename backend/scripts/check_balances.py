"""通过 ConnectionManager 检查余额"""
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
        r = await s.execute(select(ApiKey))
        keys = r.scalars().all()
    
    for k in keys:
        try:
            conn = await cm.get_connection(k.tenant_id, k.exchange, k.is_testnet)
            
            # 合约余额
            try:
                balances = await conn.adapter.get_balance(k.exchange.value, TradeType.futures)
                usdt_bal = None
                for b in balances:
                    if b.asset.upper() == 'USDT':
                        usdt_bal = b
                        break
                if usdt_bal:
                    print(f"[{k.exchange.value}] testnet={k.is_testnet} label={k.label}")
                    print(f"  USDT total={usdt_bal.total:.2f} free={usdt_bal.free:.2f} used={usdt_bal.used:.2f}")
                else:
                    print(f"[{k.exchange.value}] testnet={k.is_testnet} label={k.label}")
                    print(f"  USDT: 0 (no USDT balance)")
            except Exception as e2:
                print(f"[{k.exchange.value}] testnet={k.is_testnet} label={k.label}")
                print(f"  Balance error: {type(e2).__name__}: {e2}")
                
        except Exception as e:
            print(f"[{k.exchange.value}] testnet={k.is_testnet} label={k.label} CONN ERROR: {type(e).__name__}: {e}")

asyncio.run(main())