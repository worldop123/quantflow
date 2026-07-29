"""修复OKX实盘交易员：移除UNI + 关闭旧持仓"""
import asyncio, json, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

# OKX 合约支持的币种（排除UNI）
OKX_SYMBOLS = [
    "SOL/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "DOT/USDT:USDT", "LTC/USDT:USDT", "ATOM/USDT:USDT",
    "ETC/USDT:USDT", "MATIC/USDT:USDT",
]

LIVE_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 7,
    "atr_stop_multiple": 1.0,
    "min_stop_loss_pct": 0.005,
    "position_size_pct": 0.25,
    "micro_profit_threshold_pct": 0.006,
    "max_concurrent_positions": 4,
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": False,
    "strategy_plugin": "trend_strategy",
    "allow_short": True,
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "kline_timeframes": ["1m", "5m", "15m"],
    "kline_limit": 300,
    "decision_interval_seconds": 15,
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.005,
        "position_size_pct": 0.25,
        "micro_profit_threshold_pct": 0.006,
        "allow_short": True,
    },
}

async def main():
    async with AsyncSessionLocal() as s:
        # 1. 更新OKX实盘交易员
        cfg = dict(LIVE_CONFIG)
        cfg["symbols"] = OKX_SYMBOLS
        cfg["capital_usd"] = 16.26

        await s.execute(text(
            "UPDATE traders SET "
            "risk_level='aggressive', "
            "symbols=(:syms)::jsonb, "
            "config=(:cfg)::jsonb "
            "WHERE id='e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172'"
        ), {
            "syms": json.dumps(OKX_SYMBOLS),
            "cfg": json.dumps(cfg),
        })
        await s.commit()
        print(f"✅ OKX实盘交易员已更新: {len(OKX_SYMBOLS)}个币种 (排除UNI)")

        # 2. 关闭OKX实盘的所有旧持仓
        r = await s.execute(text(
            "UPDATE positions SET status='closed', closed_at=NOW() "
            "WHERE trader_id='e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172' AND status='open'"
        ))
        await s.commit()
        print(f"✅ 已关闭 {r.rowcount} 个OKX实盘旧持仓")

        print("\n=== 完成 ===")
        print("请重启 cc-backend: docker restart cc-backend")

asyncio.run(main())