"""v19 快速锁利配置 —— 降低止盈阈值，防止利润回吐"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select
from datetime import datetime, timezone

# v19: 快速锁利版
# 问题: v18 ETC从+14回吐到-33, SHIB+380可能随时回吐
# 修复: 降低微利止盈0.8%→快速锁利, 降低止盈3%→加速收割, 收紧止损2%→控制回撤

PAPER_CONFIG = {
    "is_testnet": True,
    "leverage": 20,
    "position_size_pct": 0.04,
    "max_concurrent_positions": 4,
    "stop_loss_pct": 0.02,                    # v19: 2.0% 止损(收紧)
    "take_profit_pct": 0.03,                  # v19: 3.0% 止盈(加速收割)
    "micro_profit_threshold_pct": 0.008,      # v19: 0.8% 微利止盈(快速锁利!)
    "min_stop_loss_pct": 0.02,
    "skip_ai_confidence_threshold": 0.35,
    "decision_interval_seconds": 12,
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
}

REAL_OKX_CONFIG = {
    "is_testnet": False,
    "leverage": 10,
    "position_size_pct": 0.85,
    "max_concurrent_positions": 1,
    "stop_loss_pct": 0.025,                   # v19: 2.5% 止损
    "take_profit_pct": 0.04,                  # v19: 4.0% 止盈
    "micro_profit_threshold_pct": 0.01,       # v19: 1.0% 微利止盈(快速锁利!)
    "min_stop_loss_pct": 0.025,
    "skip_ai_confidence_threshold": 0.45,
    "decision_interval_seconds": 20,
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
        "leverage": 10,
        "timeframe": "1m",
        "allow_short": True,
        "fast_period": 2,
        "slow_period": 6,
        "position_size_pct": 0.85,
    },
}

REAL_BINANCE_CONFIG = {
    "is_testnet": False,
    "leverage": 10,
    "position_size_pct": 0.85,
    "max_concurrent_positions": 1,
    "stop_loss_pct": 0.025,                   # v19: 2.5% 止损
    "take_profit_pct": 0.04,                  # v19: 4.0% 止盈
    "micro_profit_threshold_pct": 0.01,       # v19: 1.0% 微利止盈(快速锁利!)
    "min_stop_loss_pct": 0.025,
    "skip_ai_confidence_threshold": 0.45,
    "decision_interval_seconds": 20,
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
        "leverage": 10,
        "timeframe": "1m",
        "allow_short": True,
        "fast_period": 2,
        "slow_period": 6,
        "position_size_pct": 0.85,
    },
}

CORE_TRADERS = {
    '71c3edac-7340-4b93-adbb-2c4e1c416379': ('OKX', True, PAPER_CONFIG),
    '69c87d34-8c96-463f-bf9b-2a94c76c0882': ('Binance', True, PAPER_CONFIG),
    'e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172': ('OKX', False, REAL_OKX_CONFIG),
    '73e71cda-f333-4802-9d94-818f4d8d6d84': ('Binance', False, REAL_BINANCE_CONFIG),
}

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader))
        traders = r.scalars().all()
        
        for t in traders:
            tid = str(t.id)
            if tid in CORE_TRADERS:
                exchange, is_testnet, new_cfg = CORE_TRADERS[tid]
                label = f"{'PAPER' if is_testnet else 'REAL'}-{exchange}"
                t.config = new_cfg
                t.status = 'running'
                t.updated_at = datetime.now(tz=timezone.utc)
                print(f"[{label}] {t.name} ({tid[:8]})")
                print(f"  micro={new_cfg['micro_profit_threshold_pct']*100:.1f}% tp={new_cfg['take_profit_pct']*100:.1f}% sl={new_cfg['stop_loss_pct']*100:.1f}%")
        
        await s.commit()
        print("\n=== v19 快速锁利配置完成 ===\n")
        print("变更: 微利止盈 0.8%→快速锁利 | 止盈 3%→加速收割 | 止损 2%→控制回撤")

asyncio.run(main())