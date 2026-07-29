"""Transfer USDT from Binance testnet spot to futures."""
import asyncio
import sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import ApiKey
from saas.kms import decrypt_api_key
from common.ccxt_proxy import apply_proxy
import ccxt.async_support as ccxt


async def transfer():
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(ApiKey).where(
                ApiKey.exchange == "binance",
                ApiKey.is_testnet == True,
            )
        )
        k = r.scalars().first()
        api_key, api_secret, _ = decrypt_api_key(
            k.encrypted_key, k.encrypted_secret, k.encrypted_passphrase
        )

        config = {
            "apiKey": api_key,
            "secret": api_secret,
            "enableRateLimit": True,
            "timeout": 15000,
            "options": {"defaultType": "future"},
        }
        await apply_proxy(config)
        e = ccxt.binance(config)
        e.enable_demo_trading(True)

        # Try direct futures transfer endpoint
        try:
            result = await e.fapiPrivatePostTransfer({
                "asset": "USDT",
                "amount": "90",
                "type": 1,  # 1 = spot to USDT-margined futures
            })
            print(f"Transfer result: {result}")
        except Exception as ex:
            print(f"Transfer error: {str(ex)[:200]}")

        # Try alternative: unified transfer
        try:
            result = await e.sapiPostAssetTransfer({
                "type": "MAIN_UMFUTURE",
                "asset": "USDT",
                "amount": "90",
            })
            print(f"Unified transfer result: {result}")
        except Exception as ex:
            print(f"Unified transfer error: {str(ex)[:200]}")

        # Check futures balance
        b = await e.fetch_balance()
        usdt = b.get("USDT", {})
        free = float(usdt.get("free", 0) or 0)
        total = float(usdt.get("total", 0) or 0)
        print(f"Futures USDT: free={free} total={total}")

        await e.close()


asyncio.run(transfer())