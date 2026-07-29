"""检查所有持仓的保护状态 + local_stop_monitor 条目 + 交易员状态。

用于实时风控巡检:确认每个 open 持仓都有 SL/TP 保护,无裸仓。
"""
from __future__ import annotations

import asyncio
import logging

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader
from risk.local_stop_monitor import LocalStopMonitor
from sqlalchemy import select

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


async def main() -> None:
    async with AsyncSessionLocal() as session:
        # 1. 所有 open 持仓
        positions = (
            await session.execute(
                select(Position)
                .where(Position.status == PositionStatus.open)
                .order_by(Position.exchange, Position.symbol)
            )
        ).scalars().all()

        logger.info("=" * 70)
        logger.info("数据库 open 持仓: %d 个", len(positions))
        naked_positions = []
        for p in positions:
            prot = getattr(p, "protection_mode", None) or "?"
            sl = getattr(p, "stop_loss_price", None)
            tp = getattr(p, "take_profit_price", None)
            is_naked = prot in ("skipped", "failed", "?", None) or (sl is None and tp is None)
            flag = "  裸仓!" if is_naked else "  OK"
            logger.info(
                "%s %s %s side=%s amt=%s entry=%s sl=%s tp=%s prot=%s trader=%s",
                flag, p.exchange, p.symbol, p.side, p.amount,
                p.entry_price, sl, tp, prot, p.trader_id,
            )
            if is_naked:
                naked_positions.append(p)

        logger.info("裸仓数量: %d", len(naked_positions))

        # 2. local_stop_monitor 内存条目
        monitor = LocalStopMonitor.get_instance()
        await monitor.reload_from_db()
        entries = monitor._entries  # noqa: SLF001
        logger.info("=" * 70)
        logger.info("LocalStopMonitor 条目: %d 个", len(entries))
        for key, entry in entries.items():
            logger.info(
                "  key=%s exchange=%s symbol=%s side=%s sl=%s tp=%s amount=%s",
                key, entry.exchange_id, entry.symbol, entry.side,
                entry.stop_loss, entry.take_profit, entry.amount,
            )

        # 3. 运行中的交易员
        traders = (
            await session.execute(
                select(Trader).where(Trader.status == "running").order_by(Trader.exchange)
            )
        ).scalars().all()
        logger.info("=" * 70)
        logger.info("运行中交易员: %d 个", len(traders))
        for t in traders:
            cfg = t.config or {}
            is_testnet = cfg.get("is_testnet", False)
            sp = cfg.get("strategy_params", {}) or {}
            pos_pct = sp.get("position_size_pct", "?")
            logger.info(
                "  %s exchange=%s trade_type=%s testnet=%s pos_pct=%s symbols=%s",
                t.id, t.exchange, t.trade_type, is_testnet, pos_pct,
                cfg.get("symbols") or cfg.get("symbol"),
            )

        # 4. 裸仓告警
        if naked_positions:
            logger.error("=" * 70)
            logger.error("!!! 发现 %d 个裸仓,需立即挂止损保护 !!!", len(naked_positions))
            for p in naked_positions:
                logger.error(
                    "  裸仓: %s %s %s entry=%s amt=%s",
                    p.exchange, p.symbol, p.side, p.entry_price, p.amount,
                )


if __name__ == "__main__":
    asyncio.run(main())
