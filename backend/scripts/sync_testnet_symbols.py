"""用公共API查询测试网可用交易对"""
import asyncio, json, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def get_testnet_symbols_public():
    """用公共API查询测试网可用USDT合约"""
    import ccxt.async_support as ccxt
    
    results = {}
    
    # OKX testnet - public API doesn't need authentication
    exchange = ccxt.okx({
        'options': {'defaultType': 'swap'},
    })
    # Override to testnet URLs
    exchange.urls['api'] = exchange.urls['test']
    try:
        markets = await exchange.load_markets()
        usdt_swaps = [
            sym for sym, m in markets.items()
            if m.get('swap') and m.get('settle') == 'USDT' and ':USDT' in sym
        ]
        print(f"OKX 测试网 USDT合约: {len(usdt_swaps)} 个")
        print(f"  示例: {usdt_swaps[:15]}")
        results['okx'] = usdt_swaps
    except Exception as e:
        print(f"OKX testnet failed: {e}")
    finally:
        await exchange.close()
    
    # Binance testnet
    exchange = ccxt.binance({
        'options': {'defaultType': 'future'},
    })
    exchange.urls['api'] = {
        'public': 'https://testnet.binancefuture.com/fapi/v1',
        'private': 'https://testnet.binancefuture.com/fapi/v1',
    }
    try:
        markets = await exchange.load_markets()
        usdt_swaps = [
            sym for sym, m in markets.items()
            if m.get('swap') and m.get('settle') == 'USDT' and ':USDT' in sym
        ]
        print(f"Binance 测试网 USDT合约: {len(usdt_swaps)} 个")
        print(f"  示例: {usdt_swaps[:15]}")
        results['binance'] = usdt_swaps
    except Exception as e:
        print(f"Binance testnet failed: {e}")
    finally:
        await exchange.close()
    
    return results

async def update_paper_traders(results):
    PAPER_CONFIG = {
        "leverage": 50,
        "leverage_limit": 50,
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "atr_period": 7,
        "atr_stop_multiple": 1.0,
        "min_stop_loss_pct": 0.0035,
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
            "min_stop_loss_pct": 0.0035,
            "position_size_pct": 0.125,
            "micro_profit_threshold_pct": 0.005,
            "allow_short": True,
        },
    }
    
    async with AsyncSessionLocal() as s:
        if 'binance' in results and results['binance']:
            syms = results['binance']
            cfg = dict(PAPER_CONFIG)
            cfg['symbols'] = syms
            await s.execute(text(
                "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
                "WHERE id='69c87d34-8c96-463f-bf9b-2a94c76c0882'"
            ), {"syms": json.dumps(syms), "cfg": json.dumps(cfg)})
            await s.commit()
            print(f"✅ Binance 模拟盘: {len(syms)} 个测试网可用币种")
        
        if 'okx' in results and results['okx']:
            syms = results['okx']
            cfg = dict(PAPER_CONFIG)
            cfg['symbols'] = syms
            await s.execute(text(
                "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
                "WHERE id='71c3edac-7340-4b93-adbb-2c4e1c416379'"
            ), {"syms": json.dumps(syms), "cfg": json.dumps(cfg)})
            await s.commit()
            print(f"✅ OKX 模拟盘: {len(syms)} 个测试网可用币种")

async def main():
    results = await get_testnet_symbols_public()
    await update_paper_traders(results)
    print("\n=== 完成 ===")
    print("⚠️ 请重启 cc-backend: docker restart cc-backend")

asyncio.run(main())