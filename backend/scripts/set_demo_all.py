"""设置模拟盘交易员为ALL模式。"""
import asyncio, logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("set_all")

DEMO_IDS = [
    "69c87d34-8c96-463f-bf9b-2a94c76c0882",
    "71c3edac-7340-4b93-adbb-2c4e1c416379",
]

async def main():
    from common.db import AsyncSessionLocal
    from common.models import Trader
    from sqlalchemy import select
    async with AsyncSessionLocal() as session:
        for tid in DEMO_IDS:
            result = await session.execute(select(Trader).where(Trader.id == tid))
            t = result.scalars().first()
            if t:
                t.symbols = ["ALL"]
                logger.info("✅ %s → ALL", t.name)
        await session.commit()
        logger.info("✅ 完成")

if __name__ == "__main__":
    asyncio.run(main())