"""Configure real traders for all-currency aggressive trading."""
import asyncio
import sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus

REAL_TRADER_NAMES = ["实盘合约AI-Binance-BTC", "实盘合约AI-OKX-BTC"]

# Config optimized for tiny capital (~2-7 USDT)
REAL_TRADER_CONFIG = {
    "is_testnet": False,
    "leverage": 20,
    "position_size_pct": 0.25,  # 25% per position (higher because capital is tiny)
    "max_concurrent_positions": 2,  # Max 2 concurrent positions
    "stop_loss_pct": 0.0035,  # 0.35% tight stop
    "take_profit_pct": 0.005,  # 0.5% micro-profit
    "micro_profit_threshold_pct": 0.005,
    "skip_ai_confidence_threshold": 0.40,
    "decision_interval_seconds": 30,  # Faster decisions
    "exclude_non_crypto": True,
    "trade_type": "futures",
    "kline_timeframes": ["1m"],  # 1-minute for high frequency
    "risk_level": "high",
    "enable_short": True,
    "enable_long": True,
}


async def configure():
    async with AsyncSessionLocal() as s:
        for name in REAL_TRADER_NAMES:
            r = await s.execute(
                select(Trader).where(Trader.name == name)
            )
            trader = r.scalar_one_or_none()
            if not trader:
                print(f"NOT FOUND: {name}")
                continue

            print(f"Configuring: [{trader.name}] exchange={trader.exchange} capital={trader.capital_usd}")

            # Update config
            current_config = dict(trader.config or {})
            current_config.update(REAL_TRADER_CONFIG)
            trader.config = current_config

            # Update symbols to ALL
            trader.symbols = ["ALL"]

            # Update status to running
            trader.status = TraderStatus.running

            print(f"  -> symbols={trader.symbols}")
            print(f"  -> config keys: {list(trader.config.keys())}")
            print(f"  -> status={trader.status}")

        await s.commit()
        print("\nDone! Real traders configured and started.")


asyncio.run(configure())