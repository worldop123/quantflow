"""检查实盘账户余额"""
import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from saas.kms import decrypt_api_key
from sqlalchemy import text

async def check_balance(exchange_name, is_testnet=False):
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            f"SELECT encrypted_key, encrypted_secret, encrypted_passphrase FROM api_keys "
            f"WHERE exchange='{exchange_name}' AND is_testnet={str(is_testnet).lower()} LIMIT 1"
        ))
        row = r.fetchone()
        if not row:
            print(f"  ❌ 未找到{exchange_name} API Key")
            return
        passphrase = decrypt_api_key(row[0], row[1], row[2] if len(row) > 2 and row[2] else None)
        api_key = passphrase[0]
        secret = passphrase[1]
        pw = passphrase[2] if len(passphrase) > 2 else None
    
    import ccxt.async_support as ccxt
    if exchange_name == 'binance':
        exchange = ccxt.binance({
            'apiKey': api_key, 'secret': secret,
            'options': {'defaultType': 'future'},
        })
    else:
        exchange = ccxt.okx({
            'apiKey': api_key, 'secret': secret, 'password': pw,
            'options': {'defaultType': 'swap'},
        })
    
    try:
        balance = await exchange.fetch_balance()
        usdt = balance.get('USDT', {})
        total = float(usdt.get('total', 0))
        free = float(usdt.get('free', 0))
        used = float(usdt.get('used', 0))
        print(f"  {exchange_name.upper()} 实盘:")
        print(f"    Total: {total:.4f} USDT")
        print(f"    Free:  {free:.4f} USDT")
        print(f"    Used:  {used:.4f} USDT")
        
        positions = await exchange.fetch_positions()
        for pos in positions:
            contracts = float(pos.get('contracts', 0) or 0)
            if abs(contracts) > 0.0001:
                pnl = float(pos.get('unrealizedPnl', 0) or 0)
                print(f"    持仓: {pos['symbol']} {'LONG' if contracts > 0 else 'SHORT'} "
                      f"{abs(contracts)}张 未实现PnL={pnl:.4f}")
        return total, free, used
    finally:
        await exchange.close()

async def main():
    print("=== 实盘账户余额 ===")
    await check_balance('binance', False)
    print()
    await check_balance('okx', False)

asyncio.run(main())