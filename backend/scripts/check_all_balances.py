"""Check Binance testnet balances and try demo trading"""
import asyncio
import ccxt

async def main():
    # Check Binance Spot testnet
    print("=== Binance Spot Testnet ===")
    spot = ccxt.binance({
        'apiKey': '67b19b19e2b8e96b373b19ceb21daaafb54e37e259b4e645b03c430b9da9d629',
        'secret': 'c3b38a2a5e3e1c7e8e8c3a6e5a3d1c2d5e7f8a9b0c1d2e3f4a5b6c7d8e9f0a1b',
        'enableRateLimit': True,
        'options': {'defaultType': 'spot'},
    })
    spot.set_sandbox_mode(True)
    try:
        balance = spot.fetch_balance()
        usdt = balance.get('USDT', {})
        print(f"  USDT: free={usdt.get('free',0)} total={usdt.get('total',0)}")
        btc = balance.get('BTC', {})
        print(f"  BTC: free={btc.get('free',0)} total={btc.get('total',0)}")
    except Exception as e:
        print(f"  Error: {e}")

    # Check OKX demo futures
    print("\n=== OKX Demo Futures ===")
    okx = ccxt.okx({
        'apiKey': 'e47e5e72-ccf0-42df-9ea1-bd10f2efe2b3',
        'secret': '6631623B8E654C68B5A23C7FCB5A0E3A',
        'password': 'Huangjia2008@',
        'enableRateLimit': True,
        'options': {'defaultType': 'swap'},
    })
    okx.set_sandbox_mode(True)
    try:
        balance = okx.fetch_balance()
        usdt = balance.get('USDT', {})
        print(f"  USDT: free={usdt.get('free',0)} total={usdt.get('total',0)}")
        for k, v in balance.get('info', {}).get('data', []):
            if len(v) > 0:
                d = v[0]
                eq = float(d.get('eq', 0))
                if eq > 0:
                    print(f"  {d.get('ccy')}: equity={eq}")
    except Exception as e:
        print(f"  Error: {e}")

asyncio.run(main())