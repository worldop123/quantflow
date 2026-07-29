"""关闭 Binance XRP SHORT 持仓"""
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
        positions = await exchange.fetch_positions(['XRP/USDT:USDT'])
        if not positions:
            print("No position")
            return
        pos = positions[0]
        contracts = float(pos.get('contracts', 0) or 0)
        pos_side = pos.get('side', '')  # ccxt side: 'long' or 'short'
        print(f"Position: {pos_side} {contracts} contracts, entry={pos.get('entryPrice')}, pnl={pos.get('unrealizedPnl')}")
        
        if abs(contracts) < 0.0001:
            print("Already closed")
            return
        
        # CRITICAL: pos_side='short' means we need to BUY to close
        # pos_side='long' means we need to SELL to close
        if pos_side == 'short':
            close_side = 'buy'
        elif pos_side == 'long':
            close_side = 'sell'
        else:
            # Fallback: contracts>0 traditionally means long
            close_side = 'sell' if contracts > 0 else 'buy'
        
        amount = abs(contracts)
        print(f"Closing: {close_side} {amount} XRP/USDT:USDT")
        
        # Try close
        for params in [{}, {'reduceOnly': 'true'}]:
            try:
                print(f"  params={params}...")
                order = await exchange.create_order(
                    symbol='XRP/USDT:USDT', type='market', side=close_side, amount=amount,
                    params=params
                )
                print(f"  ✅ SUCCESS: {order.get('id')}")
                # Verify
                positions2 = await exchange.fetch_positions(['XRP/USDT:USDT'])
                if positions2:
                    p2 = positions2[0]
                    print(f"  After: contracts={p2.get('contracts')}, side={p2.get('side')}")
                return
            except Exception as e:
                print(f"  ❌ {e}")
        
        print("All attempts failed")
    finally:
        await exchange.close()

asyncio.run(main())