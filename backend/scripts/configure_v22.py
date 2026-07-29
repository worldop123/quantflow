"""v22: Optimize trader configs for aggressive profit taking + ghost patrol fix."""
import asyncio
import sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus

# v22: 激进锁利版
# 修复: Ghost Patrol _trader_map 跨 testnet/real 映射 bug
# 优化: 更激进的微利止盈, 快速锁利防止回吐
# 实盘: 提高仓位利用率, 但控制在安全范围内

CONFIGS = {
    'OKX 模拟盘合约': {
        "is_testnet": True,
        "leverage": 20,
        "position_size_pct": 0.04,               # v22: 4% (↑3%)
        "max_concurrent_positions": 4,
        "stop_loss_pct": 0.02,                    # 2% SL
        "take_profit_pct": 0.03,                  # 3% TP
        "micro_profit_threshold_pct": 0.005,      # v22: 0.5% 微利止盈(↓1%, 快速锁利!)
        "min_stop_loss_pct": 0.02,
        "skip_ai_confidence_threshold": 0.30,     # v22: 降低门槛(↓0.35)
        "decision_interval_seconds": 10,          # v22: 更快决策(↓12s)
        "exclude_non_crypto": True,
        "trade_type": "futures",
        "kline_timeframes": ["1m", "5m"],
        "risk_level": "high",
        "enable_short": True,
        "enable_long": True,
        "enabled_roles": ["market_analyst", "trader"],
        "skip_risk_review": True,
        "agent_debate_rounds": 0,
        "strategy_plugin": "trend_strategy",
        "symbols": ["ALL"],
        "strategy_params": {
            "leverage": 20,
            "timeframe": "1m",
            "allow_short": True,
            "fast_period": 2,
            "slow_period": 6,
            "position_size_pct": 0.04,
        },
    },
    'Binance 模拟盘合约': {
        "is_testnet": True,
        "leverage": 20,
        "position_size_pct": 0.04,
        "max_concurrent_positions": 4,
        "stop_loss_pct": 0.02,
        "take_profit_pct": 0.03,
        "micro_profit_threshold_pct": 0.005,
        "min_stop_loss_pct": 0.02,
        "skip_ai_confidence_threshold": 0.30,
        "decision_interval_seconds": 10,
        "exclude_non_crypto": True,
        "trade_type": "futures",
        "kline_timeframes": ["1m", "5m"],
        "risk_level": "high",
        "enable_short": True,
        "enable_long": True,
        "enabled_roles": ["market_analyst", "trader"],
        "skip_risk_review": True,
        "agent_debate_rounds": 0,
        "strategy_plugin": "trend_strategy",
        "symbols": ["ALL"],
        "strategy_params": {
            "leverage": 20,
            "timeframe": "1m",
            "allow_short": True,
            "fast_period": 2,
            "slow_period": 6,
            "position_size_pct": 0.04,
        },
    },
    '实盘合约AI-OKX-BTC': {
        "is_testnet": False,
        "leverage": 10,                           # 实盘保守杠杆
        "position_size_pct": 0.50,                # v22: 50% 仓位(↑1%, 提高利用率)
        "max_concurrent_positions": 1,            # 实盘限制1个
        "stop_loss_pct": 0.015,                   # v22: 1.5% SL(收紧)
        "take_profit_pct": 0.02,                  # v22: 2% TP(降低, 快收)
        "micro_profit_threshold_pct": 0.003,      # v22: 0.3% 微利止盈(极速锁利!)
        "min_stop_loss_pct": 0.015,
        "skip_ai_confidence_threshold": 0.45,     # 实盘高门槛
        "decision_interval_seconds": 15,
        "exclude_non_crypto": True,
        "trade_type": "futures",
        "kline_timeframes": ["1m", "5m"],
        "risk_level": "medium",                   # 实盘中风险
        "enable_short": True,
        "enable_long": True,
        "enabled_roles": ["market_analyst", "trader"],
        "skip_risk_review": True,
        "agent_debate_rounds": 0,
        "strategy_plugin": "trend_strategy",
        "symbols": ["ALL"],
        "strategy_params": {
            "leverage": 10,
            "timeframe": "1m",
            "allow_short": True,
            "fast_period": 2,
            "slow_period": 6,
            "position_size_pct": 0.50,
        },
    },
    '实盘合约AI-Binance-BTC': {
        "is_testnet": False,
        "leverage": 10,
        "position_size_pct": 0.50,
        "max_concurrent_positions": 1,
        "stop_loss_pct": 0.015,
        "take_profit_pct": 0.02,
        "micro_profit_threshold_pct": 0.003,
        "min_stop_loss_pct": 0.015,
        "skip_ai_confidence_threshold": 0.45,
        "decision_interval_seconds": 15,
        "exclude_non_crypto": True,
        "trade_type": "futures",
        "kline_timeframes": ["1m", "5m"],
        "risk_level": "medium",
        "enable_short": True,
        "enable_long": True,
        "enabled_roles": ["market_analyst", "trader"],
        "skip_risk_review": True,
        "agent_debate_rounds": 0,
        "strategy_plugin": "trend_strategy",
        "symbols": ["ALL"],
        "strategy_params": {
            "leverage": 10,
            "timeframe": "1m",
            "allow_short": True,
            "fast_period": 2,
            "slow_period": 6,
            "position_size_pct": 0.50,
        },
    },
}

async def main():
    async with AsyncSessionLocal() as s:
        for name, cfg in CONFIGS.items():
            r = await s.execute(select(Trader).where(Trader.name == name))
            trader = r.scalar_one_or_none()
            if not trader:
                print(f"  SKIP: {name} not found")
                continue
            
            old_cfg = trader.config or {}
            old_micro = old_cfg.get('micro_profit_threshold_pct', 'N/A')
            old_pos = old_cfg.get('position_size_pct', 'N/A')
            old_sl = old_cfg.get('stop_loss_pct', 'N/A')
            old_tp = old_cfg.get('take_profit_pct', 'N/A')
            
            trader.config = cfg
            print(f"  UPDATED: {name}")
            print(f"    pos: {old_pos} → {cfg['position_size_pct']}")
            print(f"    SL: {old_sl} → {cfg['stop_loss_pct']}")
            print(f"    TP: {old_tp} → {cfg['take_profit_pct']}")
            print(f"    micro: {old_micro} → {cfg['micro_profit_threshold_pct']}")
        
        await s.commit()
        print("\nAll configs updated!")

asyncio.run(main())