"""Close ALICE/USDT:USDT long position on Binance real account."""
import asyncio
import sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from execution.order_manager import OrderManager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType
import uuid


async def close_alice():
    om = OrderManager()
    async with AsyncSessionLocal() as s:
        # Hardcode the close for ALICE/USDT:USDT long on Binance mainnet
        req = OrderRequest(
            exchange="binance",
            symbol="ALICE/USDT:USDT",
            trade_type=TradeType.futures,
            side=OrderSide.sell,  # sell to close long
            order_type=OrderType.market,
            amount=150.9,
            is_testnet=False,
            reduce_only=True,
        )

        tenant_id = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")
        trader_id = uuid.UUID("73e71cda-f333-4802-9d94-818f4d8d6d84")

        try:
            resp = await om.place_order(s, tenant_id, req, trader_id)
            print(f"OK: status={resp.status} filled={resp.filled_amount} avg_price={resp.avg_price}")
        except Exception as e:
            print(f"ERROR: {e}")
            # Retry without reduce_only
            try:
                req.reduce_only = False
                resp = await om.place_order(s, tenant_id, req, trader_id)
                print(f"Retry OK: status={resp.status} filled={resp.filled_amount}")
            except Exception as e2:
                print(f"RETRY FAILED: {e2}")


asyncio.run(close_alice())