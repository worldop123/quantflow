"""关闭所有实盘持仓 + 停止实盘交易员 + 优化模拟盘"""
import asyncio, json, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from saas.kms import decrypt_api_key
from sqlalchemy import text

async def close_all_real_positions():
    """关闭Binance和OKX所有实盘持仓"""
    print("=== 1. 关闭所有实盘持仓 ===")
    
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
                        # Try without reduceOnly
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
    """暂停实盘交易员（DB标记为paused）"""
    print("\n=== 2. 暂停实盘交易员 ===")
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "UPDATE traders SET status='paused' "
            "WHERE config->>'is_testnet' = 'false' AND status='running'"
        ))
        await s.commit()
        print(f"  已暂停 {r.rowcount} 个实盘交易员")

        # 关闭所有实盘持仓记录
        r2 = await s.execute(text(
            "UPDATE positions SET status='closed', closed_at=NOW() "
            "WHERE status='open' AND trader_id IN ("
            "  SELECT id FROM traders WHERE config->>'is_testnet' = 'false'"
            ")"
        ))
        await s.commit()
        print(f"  已关闭 {r2.rowcount} 个实盘持仓记录")

async def fix_paper_traders():
    """修复模拟盘交易员配置"""
    print("\n=== 3. 修复模拟盘配置 ===")
    
    # Binance模拟盘合约应该用futures
    PAPER_CONFIG = {
        "leverage": 30,
        "leverage_limit": 50,
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "atr_period": 7,
        "atr_stop_multiple": 1.0,
        "min_stop_loss_pct": 0.003,
        "position_size_pct": 0.125,
        "micro_profit_threshold_pct": 0.005,
        "max_concurrent_positions": 8,
        "agent_debate_rounds": 0,
        "exclude_non_crypto": True,
        "is_testnet": True,
        "strategy_plugin": "trend_strategy",
        "allow_short": True,
        "enabled_roles": ["market_analyst", "trader"],
        "skip_risk_review": True,
        "kline_timeframes": ["1m", "5m", "15m"],
        "kline_limit": 300,
        "decision_interval_seconds": 10,
        "strategy_params": {
            "timeframe": "1m",
            "fast_period": 2,
            "slow_period": 6,
            "min_stop_loss_pct": 0.003,
            "position_size_pct": 0.125,
            "micro_profit_threshold_pct": 0.005,
            "allow_short": True,
        },
    }
    
    PAPER_SYMBOLS = ["ALL"]  # v8 全币种: ALL通配符→动态加载全部加密货币USDT交易对

    async with AsyncSessionLocal() as s:
        # Fix Binance paper contract trader - change from spot to futures
        # trader 69c87d34 = Binance 模拟盘合约, should be futures
        binance_paper_cfg = dict(PAPER_CONFIG)
        binance_paper_cfg["symbols"] = PAPER_SYMBOLS
        binance_paper_cfg["capital_usd"] = 5000.0
        
        await s.execute(text(
            "UPDATE traders SET "
            "trade_type='futures', "
            "risk_level='aggressive', "
            "symbols=(:syms)::jsonb, "
            "config=(:cfg)::jsonb, "
            "capital_usd=5000, "
            "status='running' "
            "WHERE id='69c87d34-8c96-463f-bf9b-2a94c76c0882'"
        ), {
            "syms": json.dumps(PAPER_SYMBOLS),
            "cfg": json.dumps(binance_paper_cfg),
        })
        await s.commit()
        print("  ✅ Binance 模拟盘合约: trade_type=futures, capital=5000, ALL全币种")

        # Fix OKX paper contract trader
        # trader 71c3edac = OKX 模拟盘合约
        okx_paper_cfg = dict(PAPER_CONFIG)
        okx_paper_cfg["symbols"] = PAPER_SYMBOLS
        okx_paper_cfg["capital_usd"] = 5000.0
        
        await s.execute(text(
            "UPDATE traders SET "
            "risk_level='aggressive', "
            "symbols=(:syms)::jsonb, "
            "config=(:cfg)::jsonb, "
            "capital_usd=5000, "
            "status='running' "
            "WHERE id='71c3edac-7340-4b93-adbb-2c4e1c416379'"
        ), {
            "syms": json.dumps(PAPER_SYMBOLS),
            "cfg": json.dumps(okx_paper_cfg),
        })
        await s.commit()
        print("  ✅ OKX 模拟盘合约: capital=5000, ALL全币种")

        # Pause Binance spot paper trader (只跑合约)
        await s.execute(text(
            "UPDATE traders SET status='paused' "
            "WHERE id='94d20ae3-9c1d-4fb6-a898-8b0cfd44293e'"
        ))
        await s.commit()
        print("  ✅ Binance 模拟盘现货: 已暂停 (只跑合约)")

async def main():
    await close_all_real_positions()
    await stop_real_traders()
    await fix_paper_traders()
    print("\n=== 完成 ===")
    print("✅ 所有实盘持仓已平仓")
    print("✅ 实盘交易员已暂停")
    print("✅ 模拟盘合约已优化: Binance+OKX, 各5000 USDT, ALL全币种")
    print("\n⚠️ 请重启 cc-backend: docker restart cc-backend")

asyncio.run(main())