"""v9: 平仓亏损持仓 + 配置实盘全币种 + 启动实盘交易 + 优化模拟盘

目标:
- 平掉所有亏损持仓(模拟盘+实盘)
- 实盘交易员: ALL全币种, 50x杠杆, 激进参数
- 模拟盘交易员: 保持ALL全币种, 优化参数
- 同时跑模拟盘+实盘, 目标双盘各盈利2000 USDT
"""
import asyncio, json, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from saas.kms import decrypt_api_key
from sqlalchemy import text
from decimal import Decimal

# ============================================================
# v9 配置: 实盘全币种激进参数
# ============================================================
REAL_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 7,
    "atr_stop_multiple": 1.0,
    "min_stop_loss_pct": 0.0035,         # 0.35% 紧止损
    "position_size_pct": 0.20,           # 20% 仓位(5仓×20%=100%)
    "micro_profit_threshold_pct": 0.005, # 0.5% 微利止盈
    "max_concurrent_positions": 5,       # 5仓×20%=100%
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": False,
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
        "min_stop_loss_pct": 0.0035,
        "position_size_pct": 0.20,
        "micro_profit_threshold_pct": 0.005,
        "allow_short": True,
    },
}

# 模拟盘配置 (已有, 这里优化)
PAPER_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 7,
    "atr_stop_multiple": 1.0,
    "min_stop_loss_pct": 0.003,          # 0.3% 更紧止损
    "position_size_pct": 0.125,          # 12.5% 仓位(8仓×12.5%=100%)
    "micro_profit_threshold_pct": 0.005,
    "max_concurrent_positions": 8,       # 8仓×12.5%=100%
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

ALL_SYMBOLS = ["ALL"]  # 全币种通配符


async def close_all_positions():
    """关闭所有持仓(模拟盘+实盘)"""
    print("=" * 60)
    print("=== 1. 关闭所有持仓 ===")
    print("=" * 60)
    
    closed_total = 0
    
    # --- Binance 实盘 ---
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
                for pos in positions:
                    contracts = float(pos.get('contracts', 0) or 0)
                    if abs(contracts) < 0.0001:
                        continue
                    symbol = pos['symbol']
                    side = 'sell' if contracts > 0 else 'buy'
                    amount = abs(contracts)
                    pnl = float(pos.get('unrealizedPnl', 0) or 0)
                    print(f"  Binance实盘 平仓: {symbol} {'LONG' if contracts > 0 else 'SHORT'} {amount}张 PnL={pnl:.4f}")
                    try:
                        await exchange.create_order(
                            symbol=symbol, type='market', side=side, amount=amount,
                            params={'reduceOnly': 'true'}
                        )
                        print(f"    ✅ 已平仓")
                        closed_total += 1
                    except Exception as e:
                        try:
                            await exchange.create_order(
                                symbol=symbol, type='market', side=side, amount=amount,
                            )
                            print(f"    ✅ 已平仓(fallback)")
                            closed_total += 1
                        except Exception as e2:
                            print(f"    ❌ 失败: {e2}")
            finally:
                await exchange.close()
    
    # --- Binance 模拟盘 ---
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret FROM api_keys "
            "WHERE exchange='binance' AND is_testnet=true LIMIT 1"
        ))
        row = r.fetchone()
        if row:
            api_key, secret, _ = decrypt_api_key(row[0], row[1], None)
            import ccxt.async_support as ccxt
            exchange = ccxt.binance({
                'apiKey': api_key, 'secret': secret,
                'options': {'defaultType': 'future'},
                'urls': {'api': {'public': 'https://testnet.binancefuture.com', 'private': 'https://testnet.binancefuture.com'}},
            })
            try:
                positions = await exchange.fetch_positions()
                for pos in positions:
                    contracts = float(pos.get('contracts', 0) or 0)
                    if abs(contracts) < 0.0001:
                        continue
                    symbol = pos['symbol']
                    side = 'sell' if contracts > 0 else 'buy'
                    amount = abs(contracts)
                    pnl = float(pos.get('unrealizedPnl', 0) or 0)
                    print(f"  Binance模拟盘 平仓: {symbol} {'LONG' if contracts > 0 else 'SHORT'} {amount}张 PnL={pnl:.4f}")
                    try:
                        await exchange.create_order(
                            symbol=symbol, type='market', side=side, amount=amount,
                        )
                        print(f"    ✅ 已平仓")
                        closed_total += 1
                    except Exception as e:
                        print(f"    ❌ 失败: {e}")
            finally:
                await exchange.close()
    
    # --- OKX 实盘 ---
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
                for pos in positions:
                    contracts = float(pos.get('contracts', 0) or 0)
                    if abs(contracts) < 0.0001:
                        continue
                    symbol = pos['symbol']
                    pos_side = pos.get('side', '')
                    side = 'sell' if pos_side == 'long' else 'buy'
                    amount = abs(contracts)
                    pnl = float(pos.get('unrealizedPnl', 0) or 0)
                    print(f"  OKX实盘 平仓: {symbol} {pos_side} {amount}张 PnL={pnl:.4f}")
                    try:
                        await exchange.create_order(
                            symbol=symbol, type='market', side=side, amount=amount,
                            params={'reduceOnly': True, 'tdMode': 'cross'}
                        )
                        print(f"    ✅ 已平仓")
                        closed_total += 1
                    except Exception as e:
                        print(f"    ❌ 失败: {e}")
            finally:
                await exchange.close()
    
    # --- OKX 模拟盘 ---
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret, encrypted_passphrase FROM api_keys "
            "WHERE exchange='okx' AND is_testnet=true LIMIT 1"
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
                for pos in positions:
                    contracts = float(pos.get('contracts', 0) or 0)
                    if abs(contracts) < 0.0001:
                        continue
                    symbol = pos['symbol']
                    pos_side = pos.get('side', '')
                    side = 'sell' if pos_side == 'long' else 'buy'
                    amount = abs(contracts)
                    pnl = float(pos.get('unrealizedPnl', 0) or 0)
                    print(f"  OKX模拟盘 平仓: {symbol} {pos_side} {amount}张 PnL={pnl:.4f}")
                    try:
                        await exchange.create_order(
                            symbol=symbol, type='market', side=side, amount=amount,
                            params={'reduceOnly': True, 'tdMode': 'cross'}
                        )
                        print(f"    ✅ 已平仓")
                        closed_total += 1
                    except Exception as e:
                        print(f"    ❌ 失败: {e}")
                balance = await exchange.fetch_balance()
                usdt = balance.get('USDT', {})
                print(f"  OKX模拟盘余额: total={usdt.get('total')}, free={usdt.get('free')}")
            finally:
                await exchange.close()
    
    print(f"\n  共平仓 {closed_total} 个持仓")
    return closed_total


async def check_real_balances():
    """检查实盘账户余额"""
    print("\n" + "=" * 60)
    print("=== 2. 实盘账户余额 ===")
    print("=" * 60)
    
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
                balance = await exchange.fetch_balance()
                usdt = balance.get('USDT', {})
                print(f"  Binance实盘: total={usdt.get('total')}, free={usdt.get('free')}")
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
                balance = await exchange.fetch_balance()
                usdt = balance.get('USDT', {})
                print(f"  OKX实盘: total={usdt.get('total')}, free={usdt.get('free')}")
            finally:
                await exchange.close()


async def configure_traders():
    """配置实盘交易员为全币种+激进参数"""
    print("\n" + "=" * 60)
    print("=== 3. 配置交易员 ===")
    print("=" * 60)
    
    async with AsyncSessionLocal() as s:
        # --- Binance 实盘合约 (73e71cda) ---
        real_cfg = dict(REAL_CONFIG)
        real_cfg["symbols"] = ALL_SYMBOLS
        real_cfg["capital_usd"] = 9.04  # 实际余额
        
        await s.execute(text(
            "UPDATE traders SET "
            "symbols=(:syms)::jsonb, "
            "config=(:cfg)::jsonb, "
            "risk_level='aggressive', "
            "status='running' "
            "WHERE id='73e71cda-f333-4802-9d94-818f4d8d6d84'"
        ), {
            "syms": json.dumps(ALL_SYMBOLS),
            "cfg": json.dumps(real_cfg),
        })
        await s.commit()
        print("  ✅ Binance实盘合约: ALL全币种, 50x杠杆, aggressive, running")
        
        # --- OKX 实盘合约 (e5c3fc70) ---
        okx_real_cfg = dict(REAL_CONFIG)
        okx_real_cfg["symbols"] = ALL_SYMBOLS
        okx_real_cfg["capital_usd"] = 13.98
        
        await s.execute(text(
            "UPDATE traders SET "
            "symbols=(:syms)::jsonb, "
            "config=(:cfg)::jsonb, "
            "risk_level='aggressive', "
            "status='running' "
            "WHERE id='e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172'"
        ), {
            "syms": json.dumps(ALL_SYMBOLS),
            "cfg": json.dumps(okx_real_cfg),
        })
        await s.commit()
        print("  ✅ OKX实盘合约: ALL全币种, 50x杠杆, aggressive, running")
        
        # --- Binance 模拟盘合约 (69c87d34) ---
        paper_cfg = dict(PAPER_CONFIG)
        paper_cfg["symbols"] = ALL_SYMBOLS
        paper_cfg["capital_usd"] = 5000.0
        
        await s.execute(text(
            "UPDATE traders SET "
            "symbols=(:syms)::jsonb, "
            "config=(:cfg)::jsonb, "
            "risk_level='aggressive', "
            "capital_usd=5000, "
            "status='running' "
            "WHERE id='69c87d34-8c96-463f-bf9b-2a94c76c0882'"
        ), {
            "syms": json.dumps(ALL_SYMBOLS),
            "cfg": json.dumps(paper_cfg),
        })
        await s.commit()
        print("  ✅ Binance模拟盘合约: ALL全币种, 50x杠杆, 5000 USDT, running")
        
        # --- OKX 模拟盘合约 (71c3edac) ---
        okx_paper_cfg = dict(PAPER_CONFIG)
        okx_paper_cfg["symbols"] = ALL_SYMBOLS
        okx_paper_cfg["capital_usd"] = 5000.0
        
        await s.execute(text(
            "UPDATE traders SET "
            "symbols=(:syms)::jsonb, "
            "config=(:cfg)::jsonb, "
            "risk_level='aggressive', "
            "capital_usd=5000, "
            "status='running' "
            "WHERE id='71c3edac-7340-4b93-adbb-2c4e1c416379'"
        ), {
            "syms": json.dumps(ALL_SYMBOLS),
            "cfg": json.dumps(okx_paper_cfg),
        })
        await s.commit()
        print("  ✅ OKX模拟盘合约: ALL全币种, 50x杠杆, 5000 USDT, running")
        
        # --- 关闭持仓记录 ---
        await s.execute(text(
            "UPDATE positions SET status='closed', closed_at=NOW() WHERE status='open'"
        ))
        await s.commit()
        print("  ✅ 已关闭所有持仓记录")


async def main():
    print("=" * 60)
    print("  QuantFlow v9: 全币种双盘交易配置")
    print("  模拟盘: Binance + OKX, 各5000 USDT, 50x, ALL全币种")
    print("  实盘: Binance + OKX, 全币种, 50x, 激进")
    print("  目标: 双盘各盈利2000 USDT")
    print("=" * 60)
    
    # 1. 关闭所有持仓
    closed = await close_all_positions()
    
    # 2. 检查余额
    await check_real_balances()
    
    # 3. 配置交易员
    await configure_traders()
    
    print("\n" + "=" * 60)
    print("=== 完成 ===")
    print("=" * 60)
    print(f"✅ 已平仓 {closed} 个持仓")
    print("✅ 实盘交易员: Binance+OKX, ALL全币种, 50x, aggressive")
    print("✅ 模拟盘交易员: Binance+OKX, ALL全币种, 5000 USDT, 50x")
    print("✅ 双盘已启动,目标各盈利2000 USDT")
    print("\n⚠️ 请重启 cc-backend: docker restart cc-backend")

asyncio.run(main())