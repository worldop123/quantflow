"""v24 config: fee-aware parameters for profitable trading.

After fee fix, reconfigure with proper risk/reward ratio:
- Fee round trip: ~0.12% (OKX/Binance taker)
- Micro-profit: 0.5% (net 0.38% after fee) — was 0.3% (net 0.18%, too thin)
- TP: 2.0% (net 1.88%) — was 1.5%
- SL: 0.8% (loss 0.92% with fee) — was 1.0%, tighter to improve R:R
- R:R = 1.88 : 0.92 = 2.04:1 → break-even win rate = 33%
- Leverage: 20x (aggressive but controlled)
- Position size: 70% (concentrate capital)
- Interval: 12s (less noise trading = less fees)
"""
import asyncio, sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus

PAPER_CONFIG = {
    "is_testnet": True,
    "leverage": 20,
    "position_size_pct": 0.04,
    "max_concurrent_positions": 4,
    "stop_loss_pct": 0.008,                   # v24: 0.8% SL (tighter, R:R 2:1)
    "take_profit_pct": 0.02,                  # v24: 2.0% TP (net 1.88% after fee)
    "micro_profit_threshold_pct": 0.005,      # v24: 0.5% micro (net 0.38% after fee)
    "min_stop_loss_pct": 0.008,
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

REAL_CONFIG = {
    "is_testnet": False,
    "leverage": 20,                           # v24: 20x aggressive
    "position_size_pct": 0.70,                # v24: 70% concentrate
    "max_concurrent_positions": 1,
    "stop_loss_pct": 0.008,                   # v24: 0.8% SL (loss 0.92% w/ fee)
    "take_profit_pct": 0.02,                  # v24: 2.0% TP (net 1.88%)
    "micro_profit_threshold_pct": 0.005,      # v24: 0.5% micro (net 0.38%)
    "min_stop_loss_pct": 0.008,
    "skip_ai_confidence_threshold": 0.40,     # v24: 0.40 (slightly higher for real)
    "decision_interval_seconds": 12,          # v24: 12s (less fee churn)
    "exclude_non_crypto": True,
    "trade_type": "futures",
    "kline_timeframes": ["1m", "5m"],
    "risk_level": "aggressive",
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
        "position_size_pct": 0.70,
    },
}

async def main():
    async with AsyncSessionLocal() as s:
        # Paper traders
        for name in ['OKX 模拟盘合约', 'Binance 模拟盘合约']:
            r = await s.execute(select(Trader).where(Trader.name == name))
            t = r.scalar_one_or_none()
            if t:
                t.config = PAPER_CONFIG
                t.status = TraderStatus.running
                print(f'  PAPER: {name} → v24 (SL 0.8%/TP 2.0%/micro 0.5%)')
        
        # Real traders
        for name in ['实盘合约AI-OKX-BTC', '实盘合约AI-Binance-BTC']:
            r = await s.execute(select(Trader).where(Trader.name == name))
            t = r.scalar_one_or_none()
            if t:
                t.config = REAL_CONFIG
                t.status = TraderStatus.running
                print(f'  REAL: {name} → v24 (SL 0.8%/TP 2.0%/micro 0.5%, 20x, 70% pos)')
        
        await s.commit()
        print('\nv24 fee-aware config applied. R:R = 2:1, break-even win rate = 33%')

asyncio.run(main())