"""设置模拟盘交易员为10个主流币(确保测试网可用)。"""
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("fix_demo")

MAJOR_SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT",
]

DEMO_IDS = [
    "69c87d34-8c96-463f-bf9b-2a94c76c0882",  # Binance Futures Demo
    "71c3edac-7340-4b93-adbb-2c4e1c416379",  # OKX Futures Demo
]


async def main():
    from common.db import AsyncSessionLocal
    from common.models import Trader
    from sqlalchemy import select

    async with AsyncSessionLocal() as session:
        for tid in DEMO_IDS:
            result = await session.execute(select(Trader).where(Trader.id == tid))
            trader = result.scalars().first()
            if not trader:
                logger.error("❌ 交易员不存在: %s", tid)
                continue

            trader.symbols = MAJOR_SYMBOLS
            logger.info("✅ %s symbols → %d 个主流币", trader.name, len(MAJOR_SYMBOLS))

        await session.commit()
        logger.info("✅ 完成,请重启后端")


if __name__ == "__main__":
    asyncio.run(main())