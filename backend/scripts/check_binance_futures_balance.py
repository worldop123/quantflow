"""Check Binance futures testnet balance"""
import asyncio
import ccxt

async def main():
    binance = ccxt.binance({
        'apiKey': '67b19b19e2b8e96b373b19ceb21daaafb54e37e259b4e645b03c430b9da9d629',
        'secret': 'c3b38a2a5e3e1c7e8e8c3a6e5a3d1c2d5e7f8a9b0c1d2e3f4a5b6c7d8e9f0a1b',
        'enableRateLimit': True,
        'options': {'defaultType': 'future'},
    })
    binance.set_sandbox_mode(True)
    
    try:
        balance = binance.fetch_balance()
        usdt = balance.get('USDT', {})
        print(f"Binance Futures Testnet Balance:")
        print(f"  USDT: free={usdt.get('free',0)} total={usdt.get('total',0)}")
        assets = balance.get('info', {}).get('assets', [])
        for a in assets:
            wb = float(a.get('walletBalance', 0))
            if wb > 0:
                print(f"  {a.get('asset')}: walletBalance={wb} unrealizedProfit={a.get('unrealizedProfit')}")
    except Exception as e:
        print(f"Error: {e}")

asyncio.run(main())