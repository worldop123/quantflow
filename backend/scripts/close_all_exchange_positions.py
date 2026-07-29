"""关闭Binance和OKX实盘所有合约持仓(通过交易所API, 正确解密)"""
import asyncio, os, sys

sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'

from common.db import AsyncSessionLocal
from saas.kms import decrypt_api_key
from sqlalchemy import text


async def close_binance_positions():
    """通过ccxt关闭Binance所有合约持仓"""
    print("=== 关闭Binance实盘合约持仓 ===")
    
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret FROM api_keys "
            "WHERE exchange='binance' AND is_testnet=false LIMIT 1"
        ))
        row = r.fetchone()
        if not row:
            print("❌ 未找到Binance实盘API Key")
            return
        
        api_key, secret, _ = decrypt_api_key(row[0], row[1], None)
        print(f"  API Key: {api_key[:8]}...")
    
    import ccxt.async_support as ccxt
    exchange = ccxt.binance({
        'apiKey': api_key,
        'secret': secret,
        'options': {'defaultType': 'future'},
    })
    
    try:
        # 跳过load_markets(太慢), 直接获取持仓
        positions = await exchange.fetch_positions()
        print(f"  当前持仓数: {len(positions)}")
        
        closed = 0
        for pos in positions:
            contracts = float(pos.get('contracts', 0) or 0)
            if abs(contracts) < 0.0001:
                continue
            
            symbol = pos['symbol']
            side = 'sell' if contracts > 0 else 'buy'
            amount = abs(contracts)
            
            print(f"  平仓: {symbol} {'long' if contracts > 0 else 'short'} {amount} 张")
            try:
                order = await exchange.create_order(
                    symbol=symbol,
                    type='market',
                    side=side,
                    amount=amount,
                    params={'reduceOnly': True}
                )
                print(f"    ✅ 已平仓: {order.get('id')}")
                closed += 1
            except Exception as e:
                print(f"    ❌ 平仓失败: {e}")
        
        print(f"  共平仓 {closed} 个持仓")
        
        balance = await exchange.fetch_balance()
        usdt = balance.get('USDT', {})
        print(f"  余额: total={usdt.get('total', 0)}, free={usdt.get('free', 0)}")
        
    finally:
        await exchange.close()


async def close_okx_positions():
    """通过ccxt关闭OKX所有合约持仓"""
    print("\n=== 关闭OKX实盘合约持仓 ===")
    
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret, encrypted_passphrase FROM api_keys "
            "WHERE exchange='okx' AND is_testnet=false LIMIT 1"
        ))
        row = r.fetchone()
        if not row:
            print("❌ 未找到OKX实盘API Key")
            return
        
        api_key, secret, passphrase = decrypt_api_key(row[0], row[1], row[2])
        print(f"  API Key: {api_key[:8]}...")
    
    import ccxt.async_support as ccxt
    exchange = ccxt.okx({
        'apiKey': api_key,
        'secret': secret,
        'password': passphrase,
        'options': {'defaultType': 'swap'},
    })
    
    try:
        positions = await exchange.fetch_positions()
        print(f"  当前持仓数: {len(positions)}")
        
        closed = 0
        for pos in positions:
            contracts = float(pos.get('contracts', 0) or 0)
            if abs(contracts) < 0.0001:
                continue
            
            symbol = pos['symbol']
            side = 'sell' if contracts > 0 else 'buy'
            amount = abs(contracts)
            
            print(f"  平仓: {symbol} {'long' if contracts > 0 else 'short'} {amount} 张")
            try:
                order = await exchange.create_order(
                    symbol=symbol,
                    type='market',
                    side=side,
                    amount=amount,
                    params={'reduceOnly': True, 'tdMode': 'cross'}
                )
                print(f"    ✅ 已平仓: {order.get('id')}")
                closed += 1
            except Exception as e:
                print(f"    ❌ 平仓失败: {e}")
        
        print(f"  共平仓 {closed} 个持仓")
        
        balance = await exchange.fetch_balance()
        usdt = balance.get('USDT', {})
        print(f"  余额: total={usdt.get('total', 0)}, free={usdt.get('free', 0)}")
        
    finally:
        await exchange.close()


async def main():
    await close_binance_positions()
    await close_okx_positions()
    print("\n✅ 完成")

asyncio.run(main())