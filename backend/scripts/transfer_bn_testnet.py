"""从Binance测试网现货转到合约"""
import asyncio, sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import ApiKey
from saas.kms import decrypt_api_key
from common.ccxt_proxy import apply_proxy
import ccxt.async_support as ccxt

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(ApiKey).where(
                ApiKey.exchange == "binance",
                ApiKey.is_testnet == True,
            )
        )
        keys = r.scalars().all()
        
        for k in keys:
            try:
                api_key, api_secret, _ = decrypt_api_key(
                    k.encrypted_key, k.encrypted_secret, k.encrypted_passphrase
                )
                
                # Spot exchange
                spot_config = {
                    "apiKey": api_key,
                    "secret": api_secret,
                    "enableRateLimit": True,
                    "timeout": 15000,
                    "options": {"defaultType": "spot"},
                }
                await apply_proxy(spot_config)
                
                spot = ccxt.binance(spot_config)
                spot.enable_demo_trading(True)
                
                # Check spot balance
                spot_bal = await spot.fetch_balance()
                usdt_spot = float(spot_bal.get('USDT', {}).get('free', 0) or 0)
                print(f"Spot USDT: {usdt_spot:.2f}")
                
                if usdt_spot > 10:
                    # Transfer 90 USDT from spot to futures
                    transfer_amount = min(90, usdt_spot - 5)
                    try:
                        # Binance universal transfer
                        result = await spot.sapiPostAssetTransfer({
                            "type": "MAIN_UMFUTURE",  # Spot to USDⓈ-M Futures
                            "asset": "USDT",
                            "amount": str(transfer_amount),
                        })
                        print(f"Transfer result: {result}")
                    except Exception as e:
                        print(f"Transfer error: {str(e)[:200]}")
                        
                        # Try alternative: futures transfer
                        try:
                            futures_config = {
                                "apiKey": api_key,
                                "secret": api_secret,
                                "enableRateLimit": True,
                                "timeout": 15000,
                                "options": {"defaultType": "future"},
                            }
                            await apply_proxy(futures_config)
                            futures = ccxt.binance(futures_config)
                            futures.enable_demo_trading(True)
                            
                            result = await futures.sapiPostAssetTransfer({
                                "type": "MAIN_UMFUTURE",
                                "asset": "USDT",
                                "amount": str(transfer_amount),
                            })
                            print(f"Futures transfer result: {result}")
                            await futures.close()
                        except Exception as e2:
                            print(f"Futures transfer error: {str(e2)[:200]}")
                
                # Check futures balance after transfer
                futures_config = {
                    "apiKey": api_key,
                    "secret": api_secret,
                    "enableRateLimit": True,
                    "timeout": 15000,
                    "options": {"defaultType": "future"},
                }
                await apply_proxy(futures_config)
                futures = ccxt.binance(futures_config)
                futures.enable_demo_trading(True)
                
                futures_bal = await futures.fetch_balance()
                usdt_futures = float(futures_bal.get('USDT', {}).get('free', 0) or 0)
                total_futures = float(futures_bal.get('USDT', {}).get('total', 0) or 0)
                print(f"Futures USDT after: free={usdt_futures:.2f} total={total_futures:.2f}")
                
                await spot.close()
                await futures.close()
                
            except Exception as ke:
                print(f"Key error: {str(ke)[:200]}")

asyncio.run(main())