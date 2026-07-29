"""实盘合约暴力盈利配置:Binance + OKX 合约激进模式。

配置要点:
- 杠杆: 50x (OKX) / 50x (Binance)
- 15个主流币种轮换(不再只看BTC)
- 1m K线快速决策, 20s决策间隔
- 紧止损 0.5%, 微利止盈 0.6%
- 跳过风控审查, 激进多空双向
- 仓位: 25%/笔, 4仓满仓
"""
import asyncio, json
from common.db import AsyncSessionLocal
from sqlalchemy import text

BINANCE_SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

OKX_SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

LIVE_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 7,
    "atr_stop_multiple": 1.0,
    "min_stop_loss_pct": 0.005,          # 0.5% 止损
    "position_size_pct": 0.25,           # 25% 仓位
    "micro_profit_threshold_pct": 0.006, # 0.6% 止盈
    "max_concurrent_positions": 4,        # 4仓×25%=100%
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": False,
    "strategy_plugin": "trend_strategy",
    "allow_short": True,
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "kline_timeframes": ["1m", "5m", "15m"],
    "kline_limit": 300,
    "decision_interval_seconds": 20,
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
        # 1. Binance 实盘合约
        config_bn = dict(LIVE_CONFIG)
        config_bn["symbols"] = BINANCE_SYMBOLS
        config_bn["capital_usd"] = 16.6  # 对齐实际余额
        
        await s.execute(text(
            "UPDATE traders SET risk_level='aggressive', capital_usd=:cap, "
            "symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
            "WHERE id='73e71cda-f333-4802-9d94-818f4d8d6d84'"
        ), {"cap": 16.6, "syms": json.dumps(BINANCE_SYMBOLS), "cfg": json.dumps(config_bn)})
        await s.commit()
        print("✅ Binance 实盘合约: capital=16.6, leverage=50, 15 symbols, aggressive")

        # 2. OKX 实盘合约
        config_okx = dict(LIVE_CONFIG)
        config_okx["symbols"] = OKX_SYMBOLS
        config_okx["capital_usd"] = 19.55  # 对齐实际余额
        
        await s.execute(text(
            "UPDATE traders SET risk_level='aggressive', capital_usd=:cap, "
            "symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
            "WHERE id='e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172'"
        ), {"cap": 19.55, "syms": json.dumps(OKX_SYMBOLS), "cfg": json.dumps(config_okx)})
        await s.commit()
        print("✅ OKX 实盘合约: capital=19.55, leverage=50, 15 symbols, aggressive")

        print("\n=== 实盘合约暴力模式已配置 ===")
        print("请重启 cc-backend 使配置生效")

asyncio.run(main())