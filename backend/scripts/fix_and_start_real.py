"""修复实盘交易员配置 + 启动"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus
from ai.trader_engine import TraderEngine
from sqlalchemy import select
import uuid
from datetime import datetime, timezone
import json

REAL_CONFIG = {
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
    "leverage_limit": 20,
    "strategy_params": {
        "leverage": 10,
        "timeframe": "1m",
        "allow_short": True,
        "fast_period": 2,
        "slow_period": 6,
        "position_size_pct": 0.5,
    },
    "strategy_plugin": "TrendStrategyPlugin",  # FIXED: correct plugin name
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
    "position_size_pct": 0.50,
    "max_concurrent_positions": 1,
}

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Trader).where(
                Trader.trade_type == 'futures',
                Trader.config['is_testnet'].astext == 'false'
            )
        )
        traders = r.scalars().all()
        
        for t in traders:
            old_cfg = dict(t.config or {})
            new_cfg = dict(REAL_CONFIG)
            new_cfg['capital_usd'] = old_cfg.get('capital_usd', 10.0)
            t.config = new_cfg
            t.status = TraderStatus.starting
            t.updated_at = datetime.now(tz=timezone.utc)
            print(f'Fixed config: {t.name} ({t.exchange.value})')
            print(f'  strategy_plugin: {old_cfg.get("strategy_plugin")} -> TrendStrategyPlugin')
        
        await s.commit()
        print(f'')
        print(f'Updated {len(traders)} real traders')
    
    # Now start them
    engine = TraderEngine.get_instance()
    for t in traders:
        print(f'')
        print(f'Starting: {t.name} ({t.exchange.value})')
        try:
            await engine.start_trader(t.id)
            print(f'  Started successfully!')
        except Exception as e:
            print(f'  Error: {e}')

asyncio.run(main())