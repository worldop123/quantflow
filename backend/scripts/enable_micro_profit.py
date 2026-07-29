"""启用微利止盈 + 确认 trader 配置。

设置 micro_profit_threshold_pct=0.005(0.5%):
- 5x 杠杆下 0.5% 价格盈利 = 2.5% 保证金盈利
- 有任何小盈利就立即卖出平仓,积少成多,避免盈利回吐
同时确认 position_size_pct=0.08(8%) 和 leverage 配置正确。
"""
from __future__ import annotations

import asyncio
import json
import logging

from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


async def main() -> None:
    async with AsyncSessionLocal() as session:
        traders = (
            await session.execute(select(Trader).where(Trader.status == "running"))
        ).scalars().all()

        logger.info("运行中交易员 %d 个,更新微利止盈配置:", len(traders))
        for t in traders:
            config = t.config or {}
            sp = config.get("strategy_params", {}) or {}

            old_micro = sp.get("micro_profit_threshold_pct", "未设置")
            old_pos = sp.get("position_size_pct", "?")
            old_lev = sp.get("leverage", "?")

            # 设置微利止盈 0.5%
            sp["micro_profit_threshold_pct"] = 0.005
            # 确保仓位占比 8%
            sp["position_size_pct"] = 0.08
            # 确保最小止损幅度 1.5%
            sp["min_stop_loss_pct"] = 0.015

            config["strategy_params"] = sp
            t.config = config

            logger.info(
                "  %s %s: micro_profit %s→0.005 pos_pct=%s leverage=%s",
                t.exchange, t.name[:25], old_micro, old_pos, old_lev,
            )

        await session.commit()
        logger.info("✓ 微利止盈已启用(0.5%%),所有 trader 配置已更新")


if __name__ == "__main__":
    asyncio.run(main())
