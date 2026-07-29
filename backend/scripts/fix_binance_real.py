"""修复 Binance 实盘 - 极小资金专用配置"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select
from datetime import datetime, timezone
import uuid

# Binance 实盘极小资金配置 (2.11 USDT)
# 问题: 5x杠杆 + 15%仓位 = 1.58 USDT/仓 < Binance最小名义价值5 USDT
# 修复: 10x杠杆 + 100%仓位 = 21.1 USDT/仓, 但仅1仓
BINANCE_REAL_MICRO = {
    "symbols": ["ALL"],
    "leverage": 10,
    "timeframe": "1m",
    "atr_period": 7,
    "is_testnet": False,
    "risk_level": "high",
    "trade_type": "futures",
    "allow_short": True,
    "enable_long": True,
    "enable_short": True,
    "fast_period": 2,
    "kline_limit": 300,
    "slow_period": 6,
    "enabled_roles": ["market_analyst", "trader"],
    "leverage_limit": 10,
    "strategy_params": {
        "leverage": 10,
        "timeframe": "1m",
        "allow_short": True,
        "fast_period": 2,
        "slow_period": 6,
        "position_size_pct": 1.0,
    },
    "strategy_plugin": "trend_strategy",
    "kline_timeframes": ["1m", "5m"],
    "skip_risk_review": True,
    "atr_stop_multiple": 1.0,
    "exclude_non_crypto": True,
    "agent_debate_rounds": 0,
    "decision_interval_seconds": 30,
    "skip_ai_confidence_threshold": 0.50,
    "stop_loss_pct": 0.02,
    "take_profit_pct": 0.03,
    "min_stop_loss_pct": 0.02,
    "micro_profit_threshold_pct": 0.01,
    "position_size_pct": 1.0,    # 100% 全部资金(极小资金必须全押)
    "max_concurrent_positions": 1,  # 仅1仓
}

async def main():
    tid = uuid.UUID('73e71cda-f333-4802-9d94-818f4d8d6d84')
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader).where(Trader.id == tid))
        t = r.scalar_one_or_none()
        if not t:
            print('Trader not found')
            return
        
        old_cfg = dict(t.config or {})
        t.config = BINANCE_REAL_MICRO
        t.updated_at = datetime.now(tz=timezone.utc)
        
        print(f'Fixed: {t.name}')
        print(f'  leverage: {old_cfg.get("leverage")} -> 10')
        print(f'  position_size: {old_cfg.get("position_size_pct")} -> 1.0 (100%)')
        print(f'  strategy_params.leverage: {old_cfg.get("strategy_params",{}).get("leverage")} -> 10')
        print(f'  Max position: 2.11 * 10 * 1.0 = 21.1 USDT')
        
        await s.commit()
        print(f'')
        print(f'Restarting backend to apply...')

asyncio.run(main())