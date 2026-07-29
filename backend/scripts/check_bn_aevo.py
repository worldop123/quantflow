"""Check Binance testnet AEVO limits."""
import asyncio, sys
sys.path.insert(0, '/app')
import ccxt.async_support as ccxt

async def check():
    exchange = ccxt.binance({
        'enableRateLimit': True,
        'options': {'defaultType': 'future'},
    })
    exchange.set_sandbox_mode(True)
    
    try:
        markets = await exchange.fetch_markets()
        for m in markets:
            sym = m.get('symbol', '')
            if 'AEVO' in sym:
                print(f'symbol={sym} type={m.get("type")}')
                limits = m.get('limits', {})
                amount = limits.get('amount', {})
                cost = limits.get('cost', {})
                print(f'  amount: min={amount.get("min")} max={amount.get("max")}')
                print(f'  cost: min={cost.get("min")} max={cost.get("max")}')
                print(f'  contractSize={m.get("contractSize")}')
                print(f'  precision amount={m.get("precision",{}).get("amount")}')
    except Exception as e:
        print(f'Error: {e}')
    finally:
        await exchange.close()

asyncio.run(check())