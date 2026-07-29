"""同步测试网符号并过滤非加密资产"""
import asyncio, json, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

PAPER_CONFIG = {
    "leverage": 50, "leverage_limit": 50,
    "timeframe": "1m", "fast_period": 2, "slow_period": 6,
    "atr_period": 7, "atr_stop_multiple": 1.0,
    "min_stop_loss_pct": 0.0035, "position_size_pct": 0.125,
    "micro_profit_threshold_pct": 0.005, "max_concurrent_positions": 8,
    "agent_debate_rounds": 0, "exclude_non_crypto": True,
    "is_testnet": True, "strategy_plugin": "trend_strategy",
    "allow_short": True,
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "kline_timeframes": ["1m", "5m", "15m"],
    "kline_limit": 300, "decision_interval_seconds": 10,
    "strategy_params": {
        "timeframe": "1m", "fast_period": 2, "slow_period": 6,
        "min_stop_loss_pct": 0.0035, "position_size_pct": 0.125,
        "micro_profit_threshold_pct": 0.005, "allow_short": True,
    },
}

async def get_binance_testnet():
    import aiohttp
    url = "https://testnet.binancefuture.com/fapi/v1/exchangeInfo"
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            data = await resp.json()
            symbols = data.get('symbols', [])
            usdt_swaps = sorted([
                s['symbol'][:-4] + '/USDT:USDT'
                for s in symbols
                if s.get('contractType') == 'PERPETUAL'
                and s.get('quoteAsset') == 'USDT'
                and s.get('status') == 'TRADING'
                and s['symbol'].endswith('USDT')
            ])
            return usdt_swaps

async def get_okx_testnet():
    import ccxt.async_support as ccxt
    exchange = ccxt.okx({'options': {'defaultType': 'swap'}})
    exchange.urls['api'] = exchange.urls['test']
    try:
        markets = await exchange.load_markets()
        usdt_swaps = sorted([
            sym for sym, m in markets.items()
            if m.get('swap') and sym.endswith(':USDT')
        ])
        return usdt_swaps
    finally:
        await exchange.close()

async def filter_crypto_only(symbols):
    """过滤非加密货币(股票/ETF/商品)"""
    from common.crypto_filter import get_crypto_bases
    
    try:
        crypto_bases = await get_crypto_bases()
        before = len(symbols)
        filtered = [
            s for s in symbols
            if s.split("/")[0].upper() in crypto_bases
        ]
        removed = before - len(filtered)
        if removed > 0:
            print(f"  过滤非加密: {before} → {len(filtered)} (移除 {removed} 个股票/ETF/商品)")
        return filtered
    except Exception as e:
        print(f"  过滤失败(保留全部): {e}")
        return symbols

async def update_traders(bn_syms, okx_syms):
    async with AsyncSessionLocal() as s:
        if bn_syms:
            cfg = dict(PAPER_CONFIG)
            cfg['symbols'] = bn_syms
            await s.execute(text(
                "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
                "WHERE id='69c87d34-8c96-463f-bf9b-2a94c76c0882'"
            ), {"syms": json.dumps(bn_syms), "cfg": json.dumps(cfg)})
            await s.commit()
            print(f"✅ Binance 模拟盘: {len(bn_syms)} 个加密币种")
        
        if okx_syms:
            cfg = dict(PAPER_CONFIG)
            cfg['symbols'] = okx_syms
            await s.execute(text(
                "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
                "WHERE id='71c3edac-7340-4b93-adbb-2c4e1c416379'"
            ), {"syms": json.dumps(okx_syms), "cfg": json.dumps(cfg)})
            await s.commit()
            print(f"✅ OKX 模拟盘: {len(okx_syms)} 个加密币种")

async def main():
    print("=== 同步测试网全币种 v8 ===")
    
    print("\n1. Binance 测试网...")
    bn = await get_binance_testnet()
    print(f"  原始: {len(bn)} 个 USDT合约")
    bn = await filter_crypto_only(bn)
    
    print("\n2. OKX 测试网...")
    okx = await get_okx_testnet()
    print(f"  原始: {len(okx)} 个 USDT合约")
    okx = await filter_crypto_only(okx)
    
    print("\n3. 更新模拟盘...")
    await update_traders(bn, okx)
    
    print(f"\n=== 完成 ===")
    print(f"Binance: {len(bn)} 个加密币种")
    print(f"OKX: {len(okx)} 个加密币种")
    print(f"总计: {len(bn) + len(okx)} 个交易对")

asyncio.run(main())