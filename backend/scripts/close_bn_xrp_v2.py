"""重试平仓 Binance XRP 持仓"""
import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from saas.kms import decrypt_api_key
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret FROM api_keys "
            "WHERE exchange='binance' AND is_testnet=false LIMIT 1"
        ))
        row = r.fetchone()
        if not row:
            print("No Binance API key found")
            return
        api_key, secret, _ = decrypt_api_key(row[0], row[1], None)
    
    import ccxt.async_support as ccxt
    exchange = ccxt.binance({
        'apiKey': api_key, 'secret': secret,
        'options': {'defaultType': 'future'},
    })
    try:
        # Check position
        positions = await exchange.fetch_positions()
        for pos in positions:
            contracts = float(pos.get('contracts', 0) or 0)
            if abs(contracts) < 0.0001:
                continue
            symbol = pos['symbol']
            print(f"Position: {symbol} contracts={contracts} entryPrice={pos.get('entryPrice')} pnl={pos.get('unrealizedPnl')}")
            
            side = 'sell' if contracts > 0 else 'buy'
            amount = abs(contracts)
            
            # Try with different params
            for params in [
                {'reduceOnly': 'true'},
                {'reduceOnly': 'true', 'type': 'MARKET'},
                {},
            ]:
                try:
                    print(f"  Trying params={params}...")
                    order = await exchange.create_order(
                        symbol=symbol, type='market', side=side, amount=amount,
                        params=params
                    )
                    print(f"  ✅ 已平仓: {order.get('id')}")
                    return
                except Exception as e:
                    print(f"  ❌ {e}")
        
        print("All attempts failed")
    finally:
        await exchange.close()

asyncio.run(main())