"""Get Binance testnet funds via API faucet."""
import asyncio
import sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import ApiKey
from saas.kms import decrypt_api_key
from common.ccxt_proxy import apply_proxy
import ccxt.async_support as ccxt


async def get_faucet():
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(ApiKey).where(
                ApiKey.exchange == "binance",
                ApiKey.is_testnet == True,
            )
        )
        keys = r.scalars().all()
        print(f"Found {len(keys)} Binance testnet keys")

        for k in keys:
            try:
                api_key, api_secret, _ = decrypt_api_key(
                    k.encrypted_key, k.encrypted_secret, k.encrypted_passphrase
                )
                print(f"Using key: {k.label} (key={api_key[:8]}...)")

                config = {
                    "apiKey": api_key,
                    "secret": api_secret,
                    "enableRateLimit": True,
                    "timeout": 15000,
                    "options": {"defaultType": "future"},
                }
                await apply_proxy(config)

                e = ccxt.binance(config)
                # Binance testnet uses demo trading, not sandbox
                e.enable_demo_trading(True)

                try:
                    b = await e.fetch_balance()
                    usdt = b.get("USDT", {})
                    free = float(usdt.get("free", 0) or 0)
                    total = float(usdt.get("total", 0) or 0)
                    print(f"  Before: USDT free={free} total={total}")

                    if total < 100:
                        # Try Binance testnet faucet
                        try:
                            result = await e.sapiPostCapitalDepositCreditApply({
                                "coin": "USDT",
                                "amount": 10000,
                            })
                            print(f"  Faucet result: {result}")
                        except Exception as fe:
                            err = str(fe)[:200]
                            print(f"  Faucet error: {err}")

                        b2 = await e.fetch_balance()
                        usdt2 = b2.get("USDT", {})
                        free2 = float(usdt2.get("free", 0) or 0)
                        total2 = float(usdt2.get("total", 0) or 0)
                        print(f"  After: USDT free={free2} total={total2}")
                        if total2 > total:
                            print(f"  SUCCESS! Added {total2 - total} USDT")
                    else:
                        print(f"  Already has sufficient balance")

                finally:
                    await e.close()

            except Exception as ke:
                import traceback
                print(f"  Key error: {ke}")
                traceback.print_exc()


asyncio.run(get_faucet())