"""紧急修复 - 缩小模拟盘仓位 + 重新配置 v16"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus
from sqlalchemy import select
from datetime import datetime, timezone
import json

# v16 紧急修复配置 - 缩小仓位避免大额亏损
# 问题: 3% position_size @ 20x = 60% 账户/仓位, 4仓并发 = 240% 暴露
# 修复: 1% position_size @ 20x = 20% 账户/仓位, 4仓并发 = 80% 暴露
PAPER_CONFIG_V16_FIX = {
    "symbols": ["ALL"],
    "leverage": 20,
    "timeframe": "1m",
    "atr_period": 7,
    "is_testnet": True,
    "risk_level": "high",
    "trade_type": "futures",
    "allow_short": True,
    "enable_long": True,
    "enable_short": True,
    "fast_period": 2,
    "kline_limit": 300,
    "slow_period": 6,
    "enabled_roles": ["market_analyst", "trader"],
    "leverage_limit": 20,
    "strategy_params": {
        "leverage": 20,
        "timeframe": "1m",
        "allow_short": True,
        "fast_period": 2,
        "slow_period": 6,
        "position_size_pct": 0.01,
    },
    "strategy_plugin": "trend_strategy",
    "kline_timeframes": ["1m", "5m"],
    "skip_risk_review": True,
    "atr_stop_multiple": 1.0,
    "exclude_non_crypto": True,
    "agent_debate_rounds": 0,
    "decision_interval_seconds": 15,
    "skip_ai_confidence_threshold": 0.40,
    # v16 参数
    "stop_loss_pct": 0.02,       # 2.0% SL
    "take_profit_pct": 0.03,     # 3.0% TP
    "min_stop_loss_pct": 0.02,   # 2.0% 最小止损
    "micro_profit_threshold_pct": 0.01,  # 1.0% 微利止盈
    "position_size_pct": 0.01,   # 1% 仓位(缩小10倍避免大额亏损)
    "max_concurrent_positions": 4,  # 4仓并发
}

async def main():
    async with AsyncSessionLocal() as s:
        # Find testnet futures traders
        r = await s.execute(
            select(Trader).where(
                Trader.trade_type == 'futures',
                Trader.config['is_testnet'].astext == 'true'
            )
        )
        traders = r.scalars().all()
        
        for t in traders:
            old_cfg = dict(t.config or {})
            old_pos = old_cfg.get('position_size_pct', '?')
            new_cfg = dict(PAPER_CONFIG_V16_FIX)
            t.config = new_cfg
            t.updated_at = datetime.now(tz=timezone.utc)
            
            print(f'Updated: {t.name} ({t.exchange.value})')
            print(f'  position_size: {old_pos} -> 0.01 (1%)')
            print(f'  SL: 2.0%, TP: 3.0%, MicroProfit: 1.0%')
        
        await s.commit()
        print(f'')
        print(f'Updated {len(traders)} testnet traders')
        print(f'')
        print(f'NOTE: 重启后端后生效。当前持仓的止损止盈仍由 LocalStopMonitor 保护。')

asyncio.run(main())