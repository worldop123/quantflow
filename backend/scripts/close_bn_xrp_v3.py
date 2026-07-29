"""关闭 Binance XRP 持仓 - 多种方式"""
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
        api_key, secret, _ = decrypt_api_key(row[0], row[1], None)
    
    import ccxt.async_support as ccxt
    exchange = ccxt.binance({
        'apiKey': api_key, 'secret': secret,
        'options': {'defaultType': 'future'},
    })
    try:
        # Check position
        positions = await exchange.fetch_positions(['XRP/USDT:USDT'])
        if not positions:
            print("No position found")
            return
        pos = positions[0]
        contracts = float(pos.get('contracts', 0) or 0)
        pos_side = pos.get('side', '')  # 'long' or 'short'
        hedged_side = pos.get('positionSide', '')  # 'LONG' or 'SHORT' in hedge mode
        print(f"Position: contracts={contracts}, side={pos_side}, positionSide={hedged_side}, entry={pos.get('entryPrice')}")
        
        if abs(contracts) < 0.0001:
            print("Already closed")
            return
        
        side = 'sell' if contracts > 0 else 'buy'
        amount = abs(contracts)
        
        # Check position mode
        try:
            pos_mode = await exchange.fapiPrivateGetPositionSideDual()
            is_hedge = pos_mode.get('dualSidePosition', False)
            print(f"Position mode: hedge={is_hedge}")
        except Exception as e:
            print(f"Could not get pos mode: {e}")
            is_hedge = False
        
        # Try different approaches
        attempts = []
        if is_hedge and hedged_side:
            attempts.append({'reduceOnly': 'true', 'positionSide': hedged_side})
        attempts.append({'reduceOnly': 'true', 'positionSide': 'BOTH'})
        attempts.append({'reduceOnly': 'true'})
        
        for params in attempts:
            try:
                print(f"Trying: {params}")
                order = await exchange.create_order(
                    symbol='XRP/USDT:USDT', type='market', side=side, amount=amount,
                    params=params
                )
                print(f"✅ SUCCESS: {order.get('id')}")
                return
            except Exception as e:
                print(f"  ❌ {e}")
        
        print("\nAll attempts failed. Position may need manual intervention.")
        
    finally:
        await exchange.close()

asyncio.run(main())