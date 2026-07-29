"""Binance testnet - 直接用 exchangeInfo endpoint"""
import asyncio, json, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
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
    """直接调用Binance testnet exchangeInfo"""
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
            print(f"Binance 测试网 USDT合约: {len(usdt_swaps)} 个")
            print(f"  示例: {usdt_swaps[:15]}")
            return usdt_swaps

async def update_binance(syms):
    async with AsyncSessionLocal() as s:
        cfg = dict(PAPER_CONFIG)
        cfg['symbols'] = syms
        await s.execute(text(
            "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
            "WHERE id='69c87d34-8c96-463f-bf9b-2a94c76c0882'"
        ), {"syms": json.dumps(syms), "cfg": json.dumps(cfg)})
        await s.commit()
        print(f"✅ Binance 模拟盘: {len(syms)} 个测试网币种")

async def main():
    syms = await get_binance_testnet()
    if syms:
        await update_binance(syms)
    print("\n=== 完成 ===")

asyncio.run(main())