"""关闭Binance XRP：先取消所有挂单，再关仓"""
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
        # 1. Cancel all open orders for XRP
        try:
            open_orders = await exchange.fetch_open_orders('XRP/USDT:USDT')
            print(f"  XRP挂单数: {len(open_orders)}")
            for o in open_orders:
                print(f"    取消: {o['id']} {o['side']} {o['amount']}")
                await exchange.cancel_order(o['id'], 'XRP/USDT:USDT')
            print(f"  ✅ 已取消所有挂单")
        except Exception as e:
            print(f"  取消挂单: {e}")

        # 2. Try close again with reduceOnly
        try:
            order = await exchange.create_order(
                symbol='XRP/USDT:USDT', type='market', side='sell',
                amount=244, params={'reduceOnly': 'true'}
            )
            print(f"  ✅ 平仓成功: {order.get('id')}")
        except Exception as e:
            print(f"  ❌ 平仓失败: {e}")

        balance = await exchange.fetch_balance()
        usdt = balance.get('USDT', {})
        total = float(usdt.get('total', 0))
        free = float(usdt.get('free', 0))
        print(f"\n  余额: total={total:.4f}, free={free:.4f}")

        positions = await exchange.fetch_positions()
        for pos in positions:
            contracts = float(pos.get('contracts', 0) or 0)
            if abs(contracts) > 0.0001:
                print(f"  持仓: {pos['symbol']} {'LONG' if contracts > 0 else 'SHORT'} {abs(contracts)} 未实现PnL={pos.get('unrealizedPnl')}")

        if total > 0:
            async with AsyncSessionLocal() as s:
                await s.execute(text(
                    "UPDATE traders SET capital_usd=:cap "
                    "WHERE id='73e71cda-f333-4802-9d94-818f4d8d6d84'"
                ), {"cap": total})
                await s.commit()
                print(f"  ✅ DB capital更新为 {total:.4f}")

    finally:
        await exchange.close()

asyncio.run(main())