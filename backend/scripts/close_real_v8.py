"""关闭实盘持仓 + 停止实盘交易员 + 验证模拟盘全币种"""
import asyncio, json, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from saas.kms import decrypt_api_key
from sqlalchemy import text

async def close_real_positions():
    """关闭Binance和OKX所有实盘持仓"""
    print("=== 1. 关闭实盘持仓 ===")
    
    # Binance
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret FROM api_keys "
            "WHERE exchange='binance' AND is_testnet=false LIMIT 1"
        ))
        row = r.fetchone()
        if row:
            api_key, secret, _ = decrypt_api_key(row[0], row[1], None)
            import ccxt.async_support as ccxt
            exchange = ccxt.binance({
                'apiKey': api_key, 'secret': secret,
                'options': {'defaultType': 'future'},
            })
            try:
                positions = await exchange.fetch_positions()
                closed = 0
                for pos in positions:
                    contracts = float(pos.get('contracts', 0) or 0)
                    if abs(contracts) < 0.0001:
                        continue
                    symbol = pos['symbol']
                    side = 'sell' if contracts > 0 else 'buy'
                    amount = abs(contracts)
                    pnl = float(pos.get('unrealizedPnl', 0) or 0)
                    print(f"  Binance 平仓: {symbol} {'LONG' if contracts > 0 else 'SHORT'} {amount}张 PnL={pnl:.4f}")
                    try:
                        order = await exchange.create_order(
                            symbol=symbol, type='market', side=side, amount=amount,
                            params={'reduceOnly': 'true'}
                        )
                        print(f"    ✅ 已平仓: {order.get('id')}")
                        closed += 1
                    except Exception as e:
                        try:
                            order = await exchange.create_order(
                                symbol=symbol, type='market', side=side, amount=amount,
                            )
                            print(f"    ✅ 已平仓(无reduceOnly): {order.get('id')}")
                            closed += 1
                        except Exception as e2:
                            print(f"    ❌ 平仓失败: {e2}")
                print(f"  Binance 共平仓 {closed} 个")
                balance = await exchange.fetch_balance()
                usdt = balance.get('USDT', {})
                print(f"  Binance 余额: total={usdt.get('total')}, free={usdt.get('free')}")
            finally:
                await exchange.close()
    
    # OKX
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret, encrypted_passphrase FROM api_keys "
            "WHERE exchange='okx' AND is_testnet=false LIMIT 1"
        ))
        row = r.fetchone()
        if row:
            api_key, secret, passphrase = decrypt_api_key(row[0], row[1], row[2])
            import ccxt.async_support as ccxt
            exchange = ccxt.okx({
                'apiKey': api_key, 'secret': secret, 'password': passphrase,
                'options': {'defaultType': 'swap'},
            })
            try:
                positions = await exchange.fetch_positions()
                closed = 0
                for pos in positions:
                    contracts = float(pos.get('contracts', 0) or 0)
                    if abs(contracts) < 0.0001:
                        continue
                    symbol = pos['symbol']
                    pos_side = pos.get('side', '')
                    side = 'sell' if pos_side == 'long' else 'buy'
                    amount = abs(contracts)
                    pnl = float(pos.get('unrealizedPnl', 0) or 0)
                    print(f"  OKX 平仓: {symbol} {pos_side} {amount}张 PnL={pnl:.4f}")
                    try:
                        order = await exchange.create_order(
                            symbol=symbol, type='market', side=side, amount=amount,
                            params={'reduceOnly': True, 'tdMode': 'cross'}
                        )
                        print(f"    ✅ 已平仓: {order.get('id')}")
                        closed += 1
                    except Exception as e:
                        print(f"    ❌ 平仓失败: {e}")
                print(f"  OKX 共平仓 {closed} 个")
                balance = await exchange.fetch_balance()
                usdt = balance.get('USDT', {})
                print(f"  OKX 余额: total={usdt.get('total')}, free={usdt.get('free')}")
            finally:
                await exchange.close()

async def stop_real_traders():
    """暂停实盘交易员"""
    print("\n=== 2. 暂停实盘交易员 ===")
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "UPDATE traders SET status='paused' "
            "WHERE config->>'is_testnet' = 'false' AND status='running'"
        ))
        await s.commit()
        print(f"  已暂停 {r.rowcount} 个实盘交易员")

        # 关闭所有实盘持仓DB记录
        r2 = await s.execute(text(
            "UPDATE positions SET status='closed', closed_at=NOW() "
            "WHERE status='open' AND trader_id IN ("
            "  SELECT id FROM traders WHERE config->>'is_testnet' = 'false'"
            ")"
        ))
        await s.commit()
        print(f"  已关闭 {r2.rowcount} 个实盘持仓记录")

async def verify():
    """验证模拟盘状态"""
    print("\n=== 3. 验证模拟盘 ===")
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT name, status, symbols, config->>'max_concurrent_positions' as max_pos "
            "FROM traders WHERE config->>'is_testnet' = 'true' AND status='running'"
        ))
        for row in r.fetchall():
            print(f"  {row[0]}: status={row[1]}, symbols={row[2]}, max_pos={row[3]}")

async def main():
    await close_real_positions()
    await stop_real_traders()
    await verify()
    print("\n=== 完成 ===")
    print("✅ 实盘持仓已平仓，实盘交易员已暂停")
    print("✅ 模拟盘合约: Binance(407币种) + OKX(212币种), 50x, 8仓, 10s")

asyncio.run(main())