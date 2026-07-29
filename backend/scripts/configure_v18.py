"""v18 核心交易员配置 —— 4个交易员全币种暴力盈利"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select
from datetime import datetime, timezone

# ---- 配置参数 ----
# 模拟盘: 44,837 USDT 资金, 20x 杠杆, 4% 仓位 = 35,870 USDT/仓, 4仓并发
PAPER_CONFIG = {
    "is_testnet": True,
    "leverage": 20,
    "position_size_pct": 0.04,
    "max_concurrent_positions": 4,
    "stop_loss_pct": 0.025,
    "take_profit_pct": 0.04,
    "micro_profit_threshold_pct": 0.012,
    "min_stop_loss_pct": 0.025,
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

# OKX 实盘: 4.69 USDT, 10x, 85% = 39.9 USDT/仓
REAL_OKX_CONFIG = {
    "is_testnet": False,
    "leverage": 10,
    "position_size_pct": 0.85,
    "max_concurrent_positions": 1,
    "stop_loss_pct": 0.03,
    "take_profit_pct": 0.05,
    "micro_profit_threshold_pct": 0.015,
    "min_stop_loss_pct": 0.03,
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

# Binance 实盘: 2.06 USDT, 10x, 85% = 17.5 USDT/仓
REAL_BINANCE_CONFIG = {
    "is_testnet": False,
    "leverage": 10,
    "position_size_pct": 0.85,
    "max_concurrent_positions": 1,
    "stop_loss_pct": 0.03,
    "take_profit_pct": 0.05,
    "micro_profit_threshold_pct": 0.015,
    "min_stop_loss_pct": 0.03,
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
                print(f"  lev={new_cfg['leverage']} pos_sz={new_cfg['position_size_pct']} max_pos={new_cfg['max_concurrent_positions']}")
                print(f"  sl={new_cfg['stop_loss_pct']} tp={new_cfg['take_profit_pct']} micro={new_cfg['micro_profit_threshold_pct']}")
                print(f"  confidence={new_cfg['skip_ai_confidence_threshold']} interval={new_cfg['decision_interval_seconds']}s")
        
        await s.commit()
        print("\n=== v18 核心交易员配置完成 ===")

asyncio.run(main())