"""停止 OKX 现货交易员 + 卖出所有现货持仓换回 USDT。

1. 调用 TraderEngine.stop_trader() 正确停止内存中的 worker
2. 查询 OKX 现货账户所有非 USDT 余额
3. 逐个市价卖出换回 USDT
4. 报告最终 USDT 余额
"""
import asyncio
import logging
import uuid

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")
SPOT_TRADER_ID = uuid.UUID("ad6ff021-502a-4bd7-abd0-49b0928bad34")

# 稳定币不卖(本身就是 USD 计价)
_STABLECOINS = frozenset({
    "USDT", "USDC", "BUSD", "DAI", "TUSD", "PAX", "USDP", "FDUSD",
    "GUSD", "USDD", "USDJ", "SUSDS", "USTC",
})


async def stop_spot_trader():
    """调用 TraderEngine.stop_trader 停止现货交易员。"""
    try:
        from ai.trader_engine import TraderEngine
        engine = TraderEngine.get_instance()
        await engine.stop_trader(SPOT_TRADER_ID, close_positions=False)
        logger.info("OKX 现货交易员已停止(TraderEngine.stop_trader)")
    except Exception as exc:
        logger.warning("停止交易员失败(可能已停止): %s", exc)

    # 双保险:DB 状态也设为 stopped
    from common.models import Trader, TraderStatus
    async with AsyncSessionLocal() as session:
        trader = await session.scalar(
            select(Trader).where(Trader.id == SPOT_TRADER_ID)
        )
        if trader and trader.status != TraderStatus.stopped:
            trader.status = TraderStatus.stopped
            await session.commit()
            logger.info("DB 状态已更新为 stopped")


async def sell_all_spot_positions():
    """卖出 OKX 现货账户所有非 USDT/非稳定币余额。"""
    cm = get_connection_manager()
    conn = await cm.get_connection(TENANT_ID, Exchange.okx, is_testnet=False)
    ccxt_inst = conn.adapter._ccxt

    # 查询现货余额
    balance = await ccxt_inst.fetch_balance({"type": "spot"})
    total = balance.get("total", {})

    # 过滤出需要卖出的币种
    to_sell = {}
    for ccy, amt in total.items():
        if not amt or float(amt) <= 0:
            continue
        if ccy in _STABLECOINS:
            continue
        to_sell[ccy] = float(amt)

    if not to_sell:
        logger.info("没有需要卖出的现货持仓(全是 USDT/稳定币)")
        return

    logger.info("待卖出币种(%d 个): %s", len(to_sell), list(to_sell.keys()))

    # 查询 OKX 现货交易对市场
    # OKX spot symbol 格式: BTC/USDT
    sold_total = 0.0
    for ccy, amount in to_sell.items():
        symbol = f"{ccy}/USDT"
        try:
            # 检查交易对是否存在
            ticker = await ccxt_inst.fetch_ticker(symbol)
            if not ticker or not ticker.get("last"):
                logger.warning("  %s: 无法获取价格,跳过", symbol)
                continue

            price = float(ticker["last"])
            notional = amount * price
            logger.info(
                "  卖出 %s: amount=%s price=%s notional=%.4f USDT",
                symbol, amount, price, notional,
            )

            if notional < 1.0:
                logger.warning("  %s: notional=%.4f < 1 USDT,跳过(dust)", symbol, notional)
                continue

            # 市价卖出
            try:
                order = await ccxt_inst.create_market_sell_order(symbol, amount)
                filled = float(order.get("filled", 0) or 0)
                cost = float(order.get("cost", 0) or 0)
                logger.info(
                    "  %s 卖出成功: filled=%s cost=%s USDT",
                    symbol, filled, cost,
                )
                sold_total += cost
            except Exception as exc:
                logger.error("  %s 卖出失败: %s", symbol, exc)

        except Exception as exc:
            logger.error("  %s 查询/卖出失败: %s", symbol, exc)

    logger.info("卖出完成,共换回约 %.4f USDT", sold_total)

    # 等待余额更新
    await asyncio.sleep(2)

    # 查询最终余额
    final_balance = await ccxt_inst.fetch_balance({"type": "spot"})
    usdt = final_balance.get("USDT", {})
    all_non_zero = {
        k: v for k, v in final_balance.get("total", {}).items()
        if v and float(v) > 0.000001 and k not in _STABLECOINS
    }
    logger.info(
        "最终 USDT 余额: total=%s free=%s used=%s",
        usdt.get("total"), usdt.get("free"), usdt.get("used"),
    )
    if all_non_zero:
        logger.info("剩余未卖出币种(可能 dust): %s", all_non_zero)


async def main():
    logger.info("=" * 60)
    logger.info("停止 OKX 现货交易员 + 卖出所有现货持仓")
    logger.info("=" * 60)

    # Step 1: 停止现货交易员
    await stop_spot_trader()
    logger.info("-" * 60)

    # Step 2: 卖出所有现货持仓
    await sell_all_spot_positions()
    logger.info("=" * 60)
    logger.info("完成")
    logger.info("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
