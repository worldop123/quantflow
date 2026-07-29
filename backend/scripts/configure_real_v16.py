"""v16 实盘交易员配置与启动"""
import asyncio, sys, json
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus
from sqlalchemy import select
from datetime import datetime, timezone

# v16 实盘配置 - 极小资金专用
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
    "strategy_plugin": "trend_strategy",
    "kline_timeframes": ["1m", "5m"],
    "skip_risk_review": True,
    "atr_stop_multiple": 1.0,
    "exclude_non_crypto": True,
    "agent_debate_rounds": 0,
    "decision_interval_seconds": 30,
    "skip_ai_confidence_threshold": 0.50,
    # v16 参数
    "stop_loss_pct": 0.02,       # 2.0% SL
    "take_profit_pct": 0.03,     # 3.0% TP
    "min_stop_loss_pct": 0.02,   # 2.0% 最小止损
    "micro_profit_threshold_pct": 0.01,  # 1.0% 微利止盈
    "position_size_pct": 0.50,   # 50% 仓位(极小资金需激进)
    "max_concurrent_positions": 1,  # 仅1仓(极小资金)
}

async def main():
    async with AsyncSessionLocal() as s:
        # Find real traders
        r = await s.execute(
            select(Trader).where(
                Trader.trade_type == 'futures',
                Trader.config['is_testnet'].astext == 'false'
            )
        )
        traders = r.scalars().all()
        
        for t in traders:
            old_cfg = dict(t.config or {})
            # Update config with v16 params
            new_cfg = dict(REAL_CONFIG)
            # Keep the exchange-specific capital_usd
            new_cfg['capital_usd'] = old_cfg.get('capital_usd', 10.0)
            
            t.config = new_cfg
            t.status = TraderStatus.starting
            t.updated_at = datetime.now(tz=timezone.utc)
            
            print(f'Updated: {t.name}')
            print(f'  exchange={t.exchange.value}')
            print(f'  status: {old_cfg.get("status","?")} -> starting')
            print(f'  leverage: {old_cfg.get("leverage")} -> 10')
            print(f'  sl: {old_cfg.get("stop_loss_pct")} -> 0.02')
            print(f'  tp: {old_cfg.get("take_profit_pct")} -> 0.03')
            print(f'  position_size: {old_cfg.get("position_size_pct")} -> 0.50')
            print(f'  max_concurrent: {old_cfg.get("max_concurrent_positions")} -> 1')
            print()
        
        await s.commit()
        print(f'Updated {len(traders)} real traders. They will auto-start on next boot or via API.')
        print()
        print('To start immediately, restart the backend or use the API:')
        print('  POST /api/traders/{id}/start')

asyncio.run(main())