"""关闭OKX SOL持仓(尝试buy方向)"""
import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from saas.kms import decrypt_api_key
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret, encrypted_passphrase FROM api_keys "
            "WHERE exchange='okx' AND is_testnet=false LIMIT 1"
        ))
        row = r.fetchone()
        api_key, secret, passphrase = decrypt_api_key(row[0], row[1], row[2])

    import ccxt.async_support as ccxt
    exchange = ccxt.okx({
        'apiKey': api_key,
        'secret': secret,
        'password': passphrase,
        'options': {'defaultType': 'swap'},
    })

    try:
        positions = await exchange.fetch_positions()
        for pos in positions:
            contracts = float(pos.get('contracts', 0) or 0)
            if abs(contracts) < 0.0001:
                continue
            symbol = pos['symbol']
            pos_side = pos.get('side', '')  # long or short
            print(f"  持仓: {symbol} contracts={contracts} side={pos_side} "
                  f"posSide={pos.get('posSide', '')} "
                  f"entryPrice={pos.get('entryPrice')} "
                  f"unrealizedPnl={pos.get('unrealizedPnl')}")

            if symbol == 'SOL/USDT:USDT':
                # Try both directions
                amount = abs(contracts)
                # If posSide is short, buy to close
                if pos_side == 'short' or pos.get('posSide') == 'short':
                    side = 'buy'
                else:
                    side = 'sell'
                print(f"  尝试平仓: {symbol} side={side} amount={amount}")
                try:
                    order = await exchange.create_order(
                        symbol=symbol, type='market', side=side, amount=amount,
                        params={'reduceOnly': True, 'tdMode': 'cross'}
                    )
                    print(f"    ✅ 已平仓: {order.get('id')}")
                except Exception as e:
                    # Try opposite direction
                    alt_side = 'buy' if side == 'sell' else 'sell'
                    print(f"    ❌ {side}失败: {e}")
                    print(f"    尝试反向: {alt_side}")
                    try:
                        order = await exchange.create_order(
                            symbol=symbol, type='market', side=alt_side, amount=amount,
                            params={'reduceOnly': True, 'tdMode': 'cross'}
                        )
                        print(f"    ✅ 已平仓({alt_side}): {order.get('id')}")
                    except Exception as e2:
                        print(f"    ❌ {alt_side}也失败: {e2}")

        # 最终余额
        balance = await exchange.fetch_balance()
        usdt = balance.get('USDT', {})
        print(f"\n最终余额: total={usdt.get('total', 0)}, free={usdt.get('free', 0)}")

    finally:
        await exchange.close()

asyncio.run(main())