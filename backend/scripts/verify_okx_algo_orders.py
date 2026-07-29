"""验证 OKX 原生止盈止损单是否真实挂在交易所。

读取数据库中 OKX open 持仓的 sl_order_id / tp_order_id,
调 OKX algo order API 确认这些条件单真实存在于交易所端,
防止"数据库标记 native 但实际未挂"的假保护裸仓风险。
"""
from __future__ import annotations

import asyncio
import logging
import uuid

from common.db import AsyncSessionLocal
from common.models import Exchange, Position, PositionStatus
from execution.connection_manager import get_connection_manager
from sqlalchemy import select

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")


async def main() -> None:
    # 1. 读取 DB 中 OKX 持仓的 algo order IDs
    async with AsyncSessionLocal() as session:
        positions = (
            await session.execute(
                select(Position).where(
                    Position.status == PositionStatus.open,
                    Position.exchange == Exchange.okx,
                )
            )
        ).scalars().all()

    if not positions:
        logger.warning("无 OKX open 持仓")
        return

    logger.info("OKX open 持仓 %d 个,验证原生条件单:", len(positions))
    expected_ids: set[str] = set()
    for p in positions:
        sl_id = str(p.sl_order_id) if p.sl_order_id else None
        tp_id = str(p.tp_order_id) if p.tp_order_id else None
        logger.info(
            "  %s sl_price=%s tp_price=%s sl_oid=%s tp_oid=%s",
            p.symbol, p.stop_loss_price, p.take_profit_price, sl_id, tp_id,
        )
        if sl_id:
            expected_ids.add(sl_id)
        if tp_id:
            expected_ids.add(tp_id)

    # 2. 连接 OKX 查询 algo pending orders
    cm = get_connection_manager()
    conn = await cm.get_connection(TENANT_ID, Exchange.okx, is_testnet=False)
    ccxt_inst = conn.adapter._ccxt  # noqa: SLF001
    ccxt_inst.options["defaultType"] = "swap"

    # 用 ccxt market id 获取正确的 OKX instId(如 ACT-USDT-SWAP)
    inst_ids = []
    for p in positions:
        try:
            market = ccxt_inst.market(p.symbol)
            inst_ids.append(market["id"])
        except Exception:  # noqa: BLE001
            inst_ids.append(p.symbol.replace("/", "-").replace(":", "-"))

    # OKX algo order 列表(条件单)。state=pending(未触发)
    # 用 ccxt 的 OKX 私有接口:GET /api/v5/trade/orders-algo-pending
    # ordType: conditional(止盈止损)、oco、trigger 等
    found_ids: set[str] = set()
    found_orders: dict[str, dict] = {}
    logger.info("查询 OKX 全部 SWAP algo pending orders(不按 instId 过滤)")

    # 查 pending(未触发)条件单
    try:
        resp = await ccxt_inst.privateGetTradeOrdersAlgoPending({
            "instType": "SWAP",
            "ordType": "conditional",
        })
        data = resp.get("data", [])
        logger.info("SWAP conditional pending: %d 个", len(data))
        for order in data:
            algo_id = order.get("algoId", "")
            state = order.get("state", "")
            side = order.get("side", "")
            inst = order.get("instId", "")
            sl_trigger = order.get("slTriggerPx", "")
            tp_trigger = order.get("tpTriggerPx", "")
            logger.info(
                "  pending algoId=%s inst=%s state=%s side=%s slTrigger=%s tpTrigger=%s",
                algo_id, inst, state, side, sl_trigger, tp_trigger,
            )
            if algo_id:
                found_ids.add(algo_id)
                found_orders[algo_id] = order
    except Exception as exc:  # noqa: BLE001
        logger.error("查询 SWAP conditional pending 失败: %s", exc)

    # 查 history(已触发/已撤销),确认条件单是否已失效
    try:
        resp = await ccxt_inst.privateGetTradeOrdersAlgoHistory({
            "instType": "SWAP",
            "ordType": "conditional",
            "state": "effective",
        })
        data = resp.get("data", [])
        logger.info("SWAP conditional history(effective 已触发): %d 个", len(data))
        for order in data[:20]:
            algo_id = order.get("algoId", "")
            state = order.get("state", "")
            inst = order.get("instId", "")
            logger.info(
                "  history algoId=%s inst=%s state=%s", algo_id, inst, state,
            )
            if algo_id:
                found_orders[algo_id] = order
    except Exception as exc:  # noqa: BLE001
        logger.error("查询 SWAP conditional history 失败: %s", exc)

    # 查 canceled(已撤销)
    try:
        resp = await ccxt_inst.privateGetTradeOrdersAlgoHistory({
            "instType": "SWAP",
            "ordType": "conditional",
            "state": "canceled",
        })
        data = resp.get("data", [])
        logger.info("SWAP conditional history(canceled 已撤销): %d 个", len(data))
        for order in data[:20]:
            algo_id = order.get("algoId", "")
            state = order.get("state", "")
            inst = order.get("instId", "")
            logger.info(
                "  canceled algoId=%s inst=%s state=%s", algo_id, inst, state,
            )
            if algo_id:
                found_orders[algo_id] = order
    except Exception as exc:  # noqa: BLE001
        logger.error("查询 SWAP conditional canceled 失败: %s", exc)

    # 3. 对比
    logger.info("=" * 60)
    logger.info("期望条件单 IDs(%d): %s", len(expected_ids), expected_ids)
    logger.info("交易所实际 IDs(%d): %s", len(found_ids), found_ids)

    missing = expected_ids - found_ids
    if missing:
        logger.error("!!! 缺失条件单(数据库有但交易所无): %s", missing)
        logger.error("!!! 这些持仓可能是裸仓,需立即补挂止损 !!!")
        # 检查缺失的单是否在 history 里(已触发/已撤销)
        for mid in missing:
            if mid in found_orders:
                o = found_orders[mid]
                logger.error(
                    "  缺失 ID %s 在 history 中找到: state=%s inst=%s(已失效!)",
                    mid, o.get("state"), o.get("instId"),
                )
    else:
        logger.info("✓ 所有原生条件单均真实存在于 OKX 交易所端,保护有效")

    try:
        await ccxt_inst.close()
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    asyncio.run(main())
