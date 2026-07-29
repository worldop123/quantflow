"""迁移 OKX 持仓:交易所原生硬条件单 -> 本地动态监控止损。

用户明确要求(2026-07-28):不相信交易所端硬止损(触发延迟/失效发现太晚),
所有止损止盈统一走 LocalStopMonitor 本地动态监控 —— 2s 轮询最新价,
触发立即主动调交易所 API 下市价 reduceOnly 平仓单。

本脚本:
1. 撤销 OKX 交易所端所有 SWAP conditional algo orders(硬止损单);
2. 将 DB 中 OKX open 持仓 protection_mode 从 native 改为 local_degraded,
   并清空 sl_order_id/tp_order_id(已撤单,ID 失效);
3. 重启 backend 后 LocalStopMonitor.reload_from_db 自动加载这些持仓进入
   本地动态监控(无需手动注册)。
"""
from __future__ import annotations

import asyncio
import logging
import uuid

from common.db import AsyncSessionLocal
from common.models import Exchange, Position, PositionStatus
from execution.connection_manager import get_connection_manager
from sqlalchemy import select, update

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")


async def main() -> None:
    # 1. 查 DB 中 OKX native 持仓
    async with AsyncSessionLocal() as session:
        positions = (
            await session.execute(
                select(Position).where(
                    Position.status == PositionStatus.open,
                    Position.exchange == Exchange.okx,
                    Position.protection_mode == "native",
                )
            )
        ).scalars().all()

    if not positions:
        logger.info("无 OKX native 持仓,无需迁移")
        return

    logger.info("待迁移 OKX native 持仓 %d 个:", len(positions))
    for p in positions:
        logger.info(
            "  %s side=%s sl=%s tp=%s sl_oid=%s tp_oid=%s",
            p.symbol, p.side, p.stop_loss_price, p.take_profit_price,
            p.sl_order_id, p.tp_order_id,
        )

    # 2. 撤销 OKX 交易所端所有 SWAP conditional algo orders
    cm = get_connection_manager()
    conn = await cm.get_connection(TENANT_ID, Exchange.okx, is_testnet=False)
    ccxt_inst = conn.adapter._ccxt  # noqa: SLF001
    ccxt_inst.options["defaultType"] = "swap"

    try:
        resp = await ccxt_inst.privateGetTradeOrdersAlgoPending({
            "instType": "SWAP",
            "ordType": "conditional",
        })
        pending = resp.get("data", [])
        logger.info("OKX 交易所端 conditional pending: %d 个", len(pending))

        for order in pending:
            algo_id = order.get("algoId", "")
            inst_id = order.get("instId", "")
            if not algo_id:
                continue
            try:
                # OKX 撤销 algo order:POST /api/v5/trade/cancel-algos
                # body: [{"algoId": "...", "instId": "..."}]
                cancel_resp = await ccxt_inst.privatePostTradeCancelAlgos(
                    [{"algoId": algo_id, "instId": inst_id}]
                )
                data = cancel_resp.get("data", [])
                ok = data and data[0].get("sCode") == "0"
                if ok:
                    logger.info("  ✓ 已撤销 algoId=%s inst=%s", algo_id, inst_id)
                else:
                    logger.warning(
                        "  ✗ 撤销失败 algoId=%s inst=%s resp=%s",
                        algo_id, inst_id, cancel_resp,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.error("  ✗ 撤销异常 algoId=%s inst=%s: %s", algo_id, inst_id, exc)
    except Exception as exc:  # noqa: BLE001
        logger.error("查询/撤销 OKX algo orders 失败: %s", exc)

    # 3. 更新 DB:protection_mode native -> local_degraded,清空 order ids
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            update(Position)
            .where(
                Position.status == PositionStatus.open,
                Position.exchange == Exchange.okx,
                Position.protection_mode == "native",
                Position.stop_loss_price.is_not(None),
                Position.take_profit_price.is_not(None),
            )
            .values(
                protection_mode="local_degraded",
                sl_order_id=None,
                tp_order_id=None,
            )
        )
        await session.commit()
        logger.info(
            "DB 已更新:%d 个 OKX 持仓 protection_mode=native -> local_degraded",
            result.rowcount,
        )

    logger.info(
        "迁移完成。重启 backend 后 LocalStopMonitor.reload_from_db 将加载这些持仓"
        "进入本地动态监控(2s 轮询,触发主动 API 平仓)。"
    )

    try:
        await ccxt_inst.close()
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    asyncio.run(main())
