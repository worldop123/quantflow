"""检查测试网可用的交易对。"""
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("check_testnet")


async def check_testnet():
    from common.db import AsyncSessionLocal
    from common.models import Exchange, ApiKey
    from sqlalchemy import select
    from execution.connection_manager import get_connection_manager

    cm = get_connection_manager()

    async with AsyncSessionLocal() as session:
        # 获取testnet API keys
        result = await session.execute(
            select(ApiKey).where(ApiKey.is_testnet.is_(True))
        )
        keys = result.scalars().all()

        for key in keys:
            exchange_id = key.exchange
            logger.info("检查 %s testnet 可用交易对...", exchange_id)

            try:
                conn = await cm.get_connection(
                    tenant_id=key.tenant_id,
                    exchange=Exchange(exchange_id),
                    is_testnet=True,
                    api_key_id=key.id,
                )
                ccxt_ex = conn.adapter._ccxt

                # 加载市场
                await ccxt_ex.load_markets()

                # 筛选USDT合约
                usdt_futures = []
                for sym, market in ccxt_ex.markets.items():
                    if market.get("swap") and market.get("quote") == "USDT" and market.get("active"):
                        usdt_futures.append(sym)

                logger.info(
                    "  %s testnet: %d 个USDT合约交易对",
                    exchange_id, len(usdt_futures),
                )

                if usdt_futures:
                    # 显示前20个
                    sample = usdt_futures[:20]
                    for s in sample:
                        logger.info("    %s", s)
                    if len(usdt_futures) > 20:
                        logger.info("    ... 还有 %d 个", len(usdt_futures) - 20)

            except Exception as e:
                logger.error("  %s testnet 检查失败: %s", exchange_id, str(e)[:200])


if __name__ == "__main__":
    asyncio.run(check_testnet())