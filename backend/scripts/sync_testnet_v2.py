"""用API Key查询测试网可用交易对并更新配置"""
import asyncio, json, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from saas.kms import decrypt_api_key
from sqlalchemy import text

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
        "timeframe": "1m", "fast_period": 2, "slow_period": 6,
        "min_stop_loss_pct": 0.0035, "position_size_pct": 0.125,
        "micro_profit_threshold_pct": 0.005, "allow_short": True,
    },
}

async def get_binance_testnet():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret FROM api_keys "
            "WHERE exchange='binance' AND is_testnet=true LIMIT 1"
        ))
        row = r.fetchone()
        if not row:
            print("No Binance testnet API key")
            return []
        api_key, secret, _ = decrypt_api_key(row[0], row[1], None)
    
    import ccxt.async_support as ccxt
    exchange = ccxt.binance({
        'apiKey': api_key, 'secret': secret,
        'options': {'defaultType': 'future'},
    })
    # Override URLs for testnet
    exchange.urls['api'] = {
        'public': 'https://testnet.binancefuture.com/fapi/v1',
        'private': 'https://testnet.binancefuture.com/fapi/v1',
        'fapiPublic': 'https://testnet.binancefuture.com/fapi/v1',
        'fapiPrivate': 'https://testnet.binancefuture.com/fapi/v1',
    }
    try:
        markets = await exchange.load_markets()
        usdt_swaps = sorted([
            sym for sym, m in markets.items()
            if m.get('swap') and sym.endswith(':USDT')
        ])
        print(f"Binance 测试网 USDT合约: {len(usdt_swaps)} 个")
        print(f"  示例: {usdt_swaps[:15]}")
        return usdt_swaps
    except Exception as e:
        print(f"Binance testnet failed: {e}")
        return []
    finally:
        await exchange.close()

async def get_okx_testnet_public():
    """OKX testnet public API"""
    import ccxt.async_support as ccxt
    exchange = ccxt.okx({'options': {'defaultType': 'swap'}})
    exchange.urls['api'] = exchange.urls['test']
    try:
        markets = await exchange.load_markets()
        usdt_swaps = sorted([
            sym for sym, m in markets.items()
            if m.get('swap') and sym.endswith(':USDT')
        ])
        print(f"OKX 测试网 USDT合约: {len(usdt_swaps)} 个")
        return usdt_swaps
    except Exception as e:
        print(f"OKX testnet failed: {e}")
        return []
    finally:
        await exchange.close()

async def update_paper_traders(bn_syms, okx_syms):
    async with AsyncSessionLocal() as s:
        if bn_syms:
            cfg = dict(PAPER_CONFIG)
            cfg['symbols'] = bn_syms
            await s.execute(text(
                "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
                "WHERE id='69c87d34-8c96-463f-bf9b-2a94c76c0882'"
            ), {"syms": json.dumps(bn_syms), "cfg": json.dumps(cfg)})
            await s.commit()
            print(f"✅ Binance 模拟盘: {len(bn_syms)} 个测试网币种")
        
        if okx_syms:
            cfg = dict(PAPER_CONFIG)
            cfg['symbols'] = okx_syms
            await s.execute(text(
                "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
                "WHERE id='71c3edac-7340-4b93-adbb-2c4e1c416379'"
            ), {"syms": json.dumps(okx_syms), "cfg": json.dumps(cfg)})
            await s.commit()
            print(f"✅ OKX 模拟盘: {len(okx_syms)} 个测试网币种")

async def main():
    okx_syms = await get_okx_testnet_public()
    bn_syms = await get_binance_testnet()
    await update_paper_traders(bn_syms, okx_syms)
    print("\n=== 完成 ===")

asyncio.run(main())