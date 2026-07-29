"""诊断 OKX/Binance 真实余额 + local_stop_monitor 监控状态 + 0G 持仓真实情况。

排查:
1. OKX 为何所有订单 51008 余额不足
2. Binance 0G 持仓是否还在交易所(ghost patrol 计数器卡 1/3)
3. local_stop_monitor 是否在监控 0G 持仓(重启后是否丢失)
4. 下单失败通知风暴:重复的 51008/-2019 通知
"""
import asyncio
import logging
import uuid

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import (
    ApiKey,
    Exchange,
    Position as PositionORM,
    PositionStatus,
    Trader,
)
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType
from risk.local_stop_monitor import LocalStopMonitor

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")


async def check_balances():
    """检查 OKX + Binance 真实余额(现货 + 合约)。"""
    cm = get_connection_manager()
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ApiKey).where(ApiKey.tenant_id == TENANT_ID)
        )
        keys = result.scalars().all()

    for key in keys:
        if key.is_testnet:
            continue  # 只查实盘
        try:
            conn = await cm.get_connection(TENANT_ID, key.exchange, key.is_testnet)
            # 现货余额
            try:
                spot_balance = await conn.adapter._ccxt.fetch_balance({"type": "spot"})
                usdt_spot = spot_balance.get("USDT", {})
                logger.info(
                    "[余额] %s spot: total=%s free=%s used=%s",
                    key.exchange.value,
                    usdt_spot.get("total"),
                    usdt_spot.get("free"),
                    usdt_spot.get("used"),
                )
            except Exception as exc:
                logger.warning("[余额] %s spot 查询失败: %s", key.exchange.value, exc)

            # 合约余额
            try:
                fut_balance = await conn.adapter._ccxt.fetch_balance({"type": "swap"})
                usdt_fut = fut_balance.get("USDT", {})
                logger.info(
                    "[余额] %s futures: total=%s free=%s used=%s",
                    key.exchange.value,
                    usdt_fut.get("total"),
                    usdt_fut.get("free"),
                    usdt_fut.get("used"),
                )
            except Exception as exc:
                logger.warning("[余额] %s futures 查询失败: %s", key.exchange.value, exc)

            # 合约持仓
            try:
                positions = await conn.adapter.get_positions(key.exchange.value, TradeType.futures)
                logger.info(
                    "[持仓] %s futures: %d 个真实持仓",
                    key.exchange.value, len(positions),
                )
                for p in positions:
                    logger.info(
                        "  -> symbol=%s side=%s amount=%s entry=%s unrealizedPnl=%s "
                        "leverage=%s",
                        p.symbol, p.side, p.amount, p.entry_price,
                        p.unrealized_pnl, p.leverage,
                    )
            except Exception as exc:
                logger.warning("[持仓] %s futures 查询失败: %s", key.exchange.value, exc)

        except Exception as exc:
            logger.error("[连接] %s 失败: %s", key.exchange.value, exc)


async def check_local_stop_monitor():
    """检查 local_stop_monitor 内存中的监控条目。"""
    monitor = LocalStopMonitor.get_instance()
    entries = await monitor.list_entries()
    logger.info("[local_stop_monitor] 内存中监控条目数: %d", len(entries))
    for e in entries:
        logger.info(
            "  -> tenant=%s exchange=%s symbol=%s side=%s amount=%s "
            "SL=%s TP=%s triggered=%s mode=%s",
            e.tenant_id, e.exchange_id, e.symbol, e.side, e.amount,
            e.stop_loss, e.take_profit, e.triggered, e.mode,
        )


async def check_open_positions():
    """检查 DB 中所有 open 持仓。"""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(PositionORM, Trader)
            .join(Trader, PositionORM.trader_id == Trader.id, isouter=True)
            .where(
                PositionORM.tenant_id == TENANT_ID,
                PositionORM.status == PositionStatus.open,
            )
        )
        rows = result.all()
    logger.info("[DB] open 持仓数: %d", len(rows))
    for pos, trader in rows:
        logger.info(
            "  -> symbol=%s exchange=%s side=%s amount=%s entry=%s "
            "SL=%s TP=%s protection=%s trader=%s is_testnet=%s",
            pos.symbol, pos.exchange.value, pos.side, pos.amount,
            pos.entry_price, pos.stop_loss_price, pos.take_profit_price,
            pos.protection_mode, trader.name if trader else None,
            (trader.config or {}).get("is_testnet") if trader else None,
        )


async def check_0g_price():
    """检查 0G 当前价格 vs SL/TP。"""
    cm = get_connection_manager()
    try:
        conn = await cm.get_connection(TENANT_ID, Exchange.binance, False)
        ticker = await conn.adapter._ccxt.fetch_ticker("0G/USDT:USDT")
        last = ticker.get("last") or ticker.get("close")
        logger.info(
            "[0G] 当前价=%s entry=0.1813 SL=0.166796 TP=0.188552 "
            "(距SL=%.2f%% 距TP=%.2f%%)",
            last,
            (last - 0.166796) / last * 100,
            (0.188552 - last) / last * 100,
        )
    except Exception as exc:
        logger.error("[0G] 价格查询失败: %s", exc)


async def main():
    logger.info("=" * 60)
    logger.info("开始诊断(余额 + 监控 + 持仓)")
    logger.info("=" * 60)
    await check_balances()
    logger.info("-" * 60)
    await check_local_stop_monitor()
    logger.info("-" * 60)
    await check_open_positions()
    logger.info("-" * 60)
    await check_0g_price()
    logger.info("=" * 60)
    logger.info("诊断完成")
    logger.info("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
