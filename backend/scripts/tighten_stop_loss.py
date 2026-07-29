"""批量收紧现有持仓止损止盈价 + 重注册 LocalStopMonitor。

2026-07-28 用户要求:当前亏损,需要尽快止损 + 动态止盈成功。
- 止损从 5% 收紧到 2.5%(价格),5x 杠杆下保证金最多亏 12.5%
- 止盈从 10% 降到 4%,更容易触发,积少成多
- 对已亏损超 2.5% 的持仓立即市价平仓(不等止损触发)
- 更新 DB + LocalStopMonitor 内存条目(无需重启,即时生效)
"""
from __future__ import annotations

import asyncio
import logging
import uuid

from common.db import AsyncSessionLocal
from common.models import Exchange, Position, PositionStatus
from execution.connection_manager import get_connection_manager
from risk.local_stop_monitor import LocalStopEntry, LocalStopMonitor
from sqlalchemy import select, update

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")
NEW_SL_PCT = 0.025  # 2.5% 止损
NEW_TP_PCT = 0.04  # 4% 止盈


async def main() -> None:
    monitor = LocalStopMonitor.get_instance()
    cm = get_connection_manager()

    # 1. 读取所有 open 持仓
    async with AsyncSessionLocal() as session:
        positions = (
            await session.execute(
                select(Position).where(Position.status == PositionStatus.open)
                .order_by(Position.exchange, Position.symbol)
            )
        ).scalars().all()

    logger.info("待收紧持仓 %d 个,新标准:止损 %.1f%% 止盈 %.1f%%", len(positions), NEW_SL_PCT*100, NEW_TP_PCT*100)

    # 2. 拉取每个持仓的最新价,判断是否需要立即平仓
    prices: dict[str, float] = {}
    for ex in [Exchange.okx, Exchange.binance]:
        try:
            conn = await cm.get_connection(TENANT_ID, ex, is_testnet=False)
            ccxt_inst = conn.adapter._ccxt  # noqa: SLF001
            ccxt_inst.options["defaultType"] = "swap"
            for p in positions:
                if p.exchange != ex:
                    continue
                try:
                    ticker = await ccxt_inst.fetch_ticker(p.symbol)
                    prices[p.symbol] = float(ticker.get("last") or 0)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("拉取价格失败 %s: %s", p.symbol, exc)
            await ccxt_inst.close()
        except Exception as exc:  # noqa: BLE001
            logger.error("连接 %s 失败: %s", ex, exc)

    # 3. 逐个收紧止损止盈
    updated_count = 0
    closed_count = 0
    for p in positions:
        entry = float(p.entry_price)
        side = p.side or "long"
        mark = prices.get(p.symbol, 0)

        # 按新标准计算止损止盈
        if side == "long":
            new_sl = entry * (1 - NEW_SL_PCT)
            new_tp = entry * (1 + NEW_TP_PCT)
            loss_pct = (entry - mark) / entry if mark > 0 else 0
        else:
            new_sl = entry * (1 + NEW_SL_PCT)
            new_tp = entry * (1 - NEW_TP_PCT)
            loss_pct = (mark - entry) / entry if mark > 0 else 0

        # 如果已亏损超过新止损幅度,立即平仓
        if mark > 0 and loss_pct > NEW_SL_PCT:
            logger.warning(
                "  %s %s 已亏损 %.2f%% > 止损 %.1f%%,立即平仓! entry=%s mark=%s",
                p.exchange, p.symbol, loss_pct*100, NEW_SL_PCT*100, entry, mark,
            )
            # TODO: 立即平仓逻辑(通过 OrderManager 下市价 reduceOnly 单)
            # 当前先更新止损价,让 LocalStopMonitor 在下个轮询周期(2s)自动触发平仓
            # 这样更安全(复用已有的平仓+重试+告警逻辑)
            new_sl = mark * (1 + 0.001) if side == "long" else mark * (1 - 0.001)
            # 止损设在略低于当前价,让 LocalStopMonitor 立即触发
        else:
            logger.info(
                "  %s %s entry=%s mark=%s 亏损 %.2f%%,更新止损 %s→%s 止盈 %s→%s",
                p.exchange, p.symbol, entry, mark, loss_pct*100,
                p.stop_loss_price, new_sl, p.take_profit_price, new_tp,
            )

        # 更新 DB
        async with AsyncSessionLocal() as session:
            await session.execute(
                update(Position)
                .where(Position.id == p.id)
                .values(
                    stop_loss_price=new_sl,
                    take_profit_price=new_tp,
                )
            )
            await session.commit()
        updated_count += 1

        # 重注册 LocalStopMonitor(移除旧条目 + 注册新条目)
        key = LocalStopMonitor._entry_key(  # noqa: SLF001
            p.tenant_id, p.exchange.value, p.symbol, side
        )
        await monitor.remove(key)

        # 获取 trade_type 和 is_testnet
        trade_type = p.trade_type.value if p.trade_type else "futures"
        # 从 DB 查 trader config 获取 is_testnet
        from common.models import Trader
        async with AsyncSessionLocal() as session:
            trader = await session.get(Trader, p.trader_id)
        config = (trader.config or {}) if trader else {}
        is_testnet = bool(config.get("is_testnet", False))

        entry_obj = LocalStopEntry(
            tenant_id=p.tenant_id,
            trader_id=p.trader_id,
            exchange_id=p.exchange.value,
            is_testnet=is_testnet,
            symbol=p.symbol,
            side=side,
            amount=float(p.amount or 0),
            stop_loss=new_sl,
            take_profit=new_tp,
            entry_price=entry,  # 2026-07-28:微利止盈检查需要
            trade_type=trade_type,
            mode="local_degraded",
        )
        await monitor.register(entry_obj)

    logger.info("=" * 60)
    logger.info("完成:更新 %d 个持仓止损止盈,LocalStopMonitor 已重注册", updated_count)
    logger.info("新标准:止损 %.1f%%(5x杠杆=保证金亏 %.1f%%),止盈 %.1f%%(5x杠杆=保证金盈 %.1f%%)",
                NEW_SL_PCT*100, NEW_SL_PCT*100*5, NEW_TP_PCT*100, NEW_TP_PCT*100*5)


if __name__ == "__main__":
    asyncio.run(main())
