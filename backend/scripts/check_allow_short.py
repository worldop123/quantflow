"""检查模拟盘交易员 allow_short 配置"""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as session:
        demo_ids = [
            "69c87d34-8c96-463f-bf9b-2a94c76c0882",  # Binance
            "71c3edac-7340-4b93-adbb-2c4e1c416379",  # OKX
        ]
        for tid in demo_ids:
            result = await session.execute(select(Trader).where(Trader.id == tid))
            t = result.scalars().first()
            if t:
                print(f"\n=== {t.name} ===")
                print(f"  config.allow_short: {t.config.get('allow_short')}")
                print(f"  config.strategy_params.allow_short: {t.config.get('strategy_params', {}).get('allow_short')}")
                # Check what the strategy would receive
                strategy_config = dict(t.config)
                strategy_params = strategy_config.pop("strategy_params", None)
                if isinstance(strategy_params, dict):
                    for k, v in strategy_params.items():
                        strategy_config.setdefault(k, v)
                print(f"  strategy_config.allow_short (after expand): {strategy_config.get('allow_short')}")
                print(f"  strategy_config.fast_period: {strategy_config.get('fast_period')}")
                print(f"  strategy_config.slow_period: {strategy_config.get('slow_period')}")

asyncio.run(main())