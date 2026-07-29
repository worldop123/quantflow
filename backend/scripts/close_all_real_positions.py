"""关闭所有实盘持仓 - 使用backend的connection_manager(自动解密API key)。"""
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("close_positions")


async def close_all():
    from common.db import AsyncSessionLocal
    from common.models import Position, Exchange
    from sqlalchemy import select, update
    from execution.connection_manager import get_connection_manager

    cm = get_connection_manager()

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Position).where(Position.status == "open")
        )
        positions = result.scalars().all()

        if not positions:
            logger.info("✅ 没有开仓持仓,无需平仓")
            return

        logger.info("找到 %d 个开仓持仓,开始平仓...", len(positions))

        for p in positions:
            exchange_id = p.exchange.value if hasattr(p.exchange, 'value') else str(p.exchange)
            symbol = str(p.symbol)
            side = str(p.side)
            amount = float(p.amount)
            tenant_id = p.tenant_id

            try:
                conn = await cm.get_connection(
                    tenant_id=tenant_id,
                    exchange=Exchange(exchange_id),
                    is_testnet=False,
                )
                ccxt_ex = conn.adapter._ccxt

                close_side = "sell" if side == "long" else "buy"
                params = {"reduceOnly": True}

                logger.info(
                    "🔄 平仓 %s %s %s: %s %s units",
                    exchange_id, symbol, side, close_side, amount,
                )

                order = await ccxt_ex.create_order(
                    symbol=symbol,
                    type="market",
                    side=close_side,
                    amount=amount,
                    params=params,
                )

                stmt = (
                    update(Position)
                    .where(Position.id == p.id)
                    .values(status="closed")
                )
                await session.execute(stmt)
                await session.commit()

                logger.info(
                    "✅ 平仓成功 %s %s: order=%s filled=%s avg=%s",
                    exchange_id, symbol,
                    order.get("id"), order.get("filled"), order.get("average"),
                )

            except Exception as e:
                logger.error("❌ 平仓失败 %s %s: %s", exchange_id, symbol, str(e)[:300])

    logger.info("✅ 平仓完成")


if __name__ == "__main__":
    asyncio.run(close_all())