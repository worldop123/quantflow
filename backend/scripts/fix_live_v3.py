"""实盘暴力盈利 v3: 移除大市值币种(BTC/ETH/BNB), 专注小币种高频交易"""
import asyncio, json, os, sys

sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'

from common.db import AsyncSessionLocal
from sqlalchemy import text

# 小币种列表: 去掉BTC/ETH/BNB (最低下单量太大, 消耗过多保证金)
# 保留12个中小市值币种, 确保每笔下单量都满足交易所最小要求
SMALL_SYMBOLS = [
    "SOL/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

AGGRESSIVE_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 5,
    "atr_stop_multiple": 0.8,
    "min_stop_loss_pct": 0.003,
    "position_size_pct": 0.30,
    "micro_profit_threshold_pct": 0.005,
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
        "min_stop_loss_pct": 0.003,
        "position_size_pct": 0.30,
        "micro_profit_threshold_pct": 0.005,
        "allow_short": True,
    },
}

BINANCE_ID = "73e71cda-f333-4802-9d94-818f4d8d6d84"
OKX_ID = "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172"


async def main():
    async with AsyncSessionLocal() as s:
        # 更新Binance
        r = await s.execute(text(
            "SELECT capital_usd FROM traders WHERE id=:id"
        ), {"id": BINANCE_ID})
        row = r.fetchone()
        cap_bn = float(row[0]) if row else 16.6
        
        config_bn = dict(AGGRESSIVE_CONFIG)
        config_bn["symbols"] = SMALL_SYMBOLS
        
        await s.execute(text(
            "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb "
            "WHERE id=:id"
        ), {
            "syms": json.dumps(SMALL_SYMBOLS),
            "cfg": json.dumps(config_bn),
            "id": BINANCE_ID,
        })
        print(f"✅ Binance: 12 symbols (no BTC/ETH/BNB), capital={cap_bn}")
        
        # 更新OKX
        r = await s.execute(text(
            "SELECT capital_usd FROM traders WHERE id=:id"
        ), {"id": OKX_ID})
        row = r.fetchone()
        cap_okx = float(row[0]) if row else 19.55
        
        config_okx = dict(AGGRESSIVE_CONFIG)
        config_okx["symbols"] = SMALL_SYMBOLS
        
        await s.execute(text(
            "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb "
            "WHERE id=:id"
        ), {
            "syms": json.dumps(SMALL_SYMBOLS),
            "cfg": json.dumps(config_okx),
            "id": OKX_ID,
        })
        print(f"✅ OKX: 12 symbols (no BTC/ETH/BNB), capital={cap_okx}")
        
        await s.commit()
    
    print("\n✅ 配置已更新(无需重启, worker 下一轮自动读取新 symbols)")

asyncio.run(main())