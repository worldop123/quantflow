"""Resume real traders with aggressive config to recover losses."""
import asyncio, sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus

# v23 激进回本版:
# - 杠杆提到 20x (实盘)
# - 仓位利用率 80% (集中资金)
# - 微利止盈 0.3% (快速锁利)
# - 止盈 1.5% (快速收割)
# - 止损 1.0% (严控亏损,不让单笔亏太多)
# - 决策间隔 8s (更频繁)
# - 信号门槛降低 0.35 (更多交易机会)

AGGRESSIVE_REAL_CONFIG = {
    "is_testnet": False,
    "leverage": 20,                           # v23: 20x (↑10x, 激进)
    "position_size_pct": 0.80,                # v23: 80% 仓位 (↑50%, 集中资金)
    "max_concurrent_positions": 1,            # 1个仓位集中火力
    "stop_loss_pct": 0.01,                    # v23: 1.0% SL (↓1.5%, 严控亏损)
    "take_profit_pct": 0.015,                 # v23: 1.5% TP (↓2%, 快收)
    "micro_profit_threshold_pct": 0.003,      # 0.3% 微利止盈
    "min_stop_loss_pct": 0.01,
    "skip_ai_confidence_threshold": 0.35,     # v23: 降低门槛 (↓0.45)
    "decision_interval_seconds": 8,           # v23: 8s (↓15s, 更频繁)
    "exclude_non_crypto": True,
    "trade_type": "futures",
    "kline_timeframes": ["1m", "5m"],
    "risk_level": "aggressive",               # v23: 激进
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
        "position_size_pct": 0.80,
    },
}

async def main():
    async with AsyncSessionLocal() as s:
        for name in ['实盘合约AI-OKX-BTC', '实盘合约AI-Binance-BTC']:
            r = await s.execute(select(Trader).where(Trader.name == name))
            t = r.scalar_one_or_none()
            if not t:
                print(f'  SKIP: {name} not found')
                continue
            
            old_cfg = t.config or {}
            print(f'  UPDATING: {name}')
            print(f'    lev: {old_cfg.get("leverage")} → 20x')
            print(f'    pos: {old_cfg.get("position_size_pct")} → 80%')
            print(f'    SL: {old_cfg.get("stop_loss_pct")} → 1.0%')
            print(f'    TP: {old_cfg.get("take_profit_pct")} → 1.5%')
            print(f'    interval: {old_cfg.get("decision_interval_seconds")} → 8s')
            print(f'    confidence: {old_cfg.get("skip_ai_confidence_threshold")} → 0.35')
            
            t.config = AGGRESSIVE_REAL_CONFIG
            t.status = TraderStatus.running
            print(f'    STATUS: → running')
        
        await s.commit()
        print('\nAll real traders resumed with aggressive config!')

asyncio.run(main())