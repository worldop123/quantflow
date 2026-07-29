"""为 ghost_patrol 接管的持仓补设止盈止损并注册到 local_stop_monitor。

ghost_patrol 接管系统管理持仓时跳过了 SL/TP 补挂（"交给trader监控"），
但 trader 的 local_stop_monitor 只监控显式注册的持仓，不从 DB 自动加载。
导致接管持仓成为裸仓（无止盈止损保护）。

本脚本：
1. 查询所有 open 持仓中无 SL/TP 的合约持仓
2. 按 trader config 计算 SL/TP
3. 更新 DB
4. 注册到 local_stop_monitor
"""
import asyncio
import json
import logging
import uuid
from decimal import Decimal

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import (
    Exchange,
    Position as PositionORM,
    PositionStatus,
    Trader,
    TraderTradeType,
)
from risk.local_stop_monitor import LocalStopEntry, LocalStopMonitor

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")


async def fix_positions():
    """为无 SL/TP 的 open 合约持仓补设保护。"""
    monitor = LocalStopMonitor.get_instance()
    fixed = 0

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(PositionORM, Trader)
            .join(Trader, PositionORM.trader_id == Trader.id)
            .where(
                PositionORM.tenant_id == TENANT_ID,
                PositionORM.status == PositionStatus.open,
                PositionORM.trade_type == TraderTradeType.futures,
                PositionORM.stop_loss_price.is_(None),
            )
        )
        rows = result.all()

        for pos, trader in rows:
            config = trader.config or {}
            sl_pct = float(config.get("stop_loss_pct", 8.0)) / 100.0
            tp_pct = float(config.get("take_profit_pct", 4.0)) / 100.0
            entry = float(pos.entry_price or 0)
            if entry <= 0:
                logger.warning(f"跳过 {pos.symbol}: entry_price={entry}")
                continue

            side = (pos.side or "long").lower()
            if side == "long":
                sl_price = round(entry * (1 - sl_pct), 6)
                tp_price = round(entry * (1 + tp_pct), 6)
            else:
                sl_price = round(entry * (1 + sl_pct), 6)
                tp_price = round(entry * (1 - tp_pct), 6)

            pos.stop_loss_price = Decimal(str(sl_price))
            pos.take_profit_price = Decimal(str(tp_price))
            pos.protection_mode = "local_degraded"
            pos.updated_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)

            # 注册到 local_stop_monitor
            entry_obj = LocalStopEntry(
                tenant_id=pos.tenant_id,
                trader_id=pos.trader_id,
                exchange_id=pos.exchange.value,
                is_testnet=False,
                symbol=pos.symbol,
                side=side,
                amount=float(pos.amount or 0),
                stop_loss=sl_price,
                take_profit=tp_price,
                trade_type="futures",
                mode="local_degraded",
            )
            await monitor.register(entry_obj)

            logger.info(
                f"补设保护: {pos.symbol} side={side} entry={entry} "
                f"SL={sl_price} TP={tp_price} amount={float(pos.amount)} trader={trader.name}"
            )
            fixed += 1

        await session.commit()

    logger.info(f"完成:共修复 {fixed} 个持仓的止盈止损保护")
    return fixed


async def main():
    await fix_positions()


asyncio.run(main())
