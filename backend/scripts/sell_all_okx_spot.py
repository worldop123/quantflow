"""清空 OKX 现货账户所有非 USDT/非稳定币持仓,释放合约保证金。

2026-07-28:OKX 统一账户模式下,现货山寨币占用保证金但折算率低,
导致合约可用 USDT 不足(free=0.74)。卖掉所有山寨币换成 USDT。

处理策略:
1. 查询 spot 账户所有非 USDT/非稳定币余额
2. 逐个市价卖出(notional >= 1 USDT 的)
3. 对 dust(notional < 1 USDT)记录,尝试 reduce-only 或跳过
4. 验证最终 USDT free 余额
"""

from __future__ import annotations

import asyncio
import logging
import uuid

from execution.connection_manager import get_connection_manager
from common.models import Exchange

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("sell_okx")

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")

# 稳定币不卖(本身就是 USD 计价)
_STABLECOINS = frozenset({
    "USDT", "USDC", "BUSD", "DAI", "TUSD", "PAX", "USDP", "FDUSD",
    "GUSD", "USDD", "USDJ", "SUSDS", "USTC",
})


async def main() -> None:
    cm = get_connection_manager()
    conn = await cm.get_connection(TENANT_ID, Exchange.okx, is_testnet=False)
    ccxt_inst = conn.adapter._ccxt

    # ---- 1. 查询现货余额 ----
    logger.info("=" * 60)
    logger.info("【1】查询 OKX 现货账户余额")
    logger.info("=" * 60)

    ccxt_inst.options["defaultType"] = "spot"
    balance = await ccxt_inst.fetch_balance({"type": "spot"})
    total = balance.get("total", {})

    to_sell: dict[str, float] = {}
    for ccy, amt in total.items():
        if not amt or float(amt) <= 0:
            continue
        if ccy in _STABLECOINS:
            continue
        to_sell[ccy] = float(amt)

    if not to_sell:
        logger.info("没有需要卖出的山寨币(全是 USDT/稳定币)")
    else:
        logger.info("待卖出币种(%d 个): %s", len(to_sell), list(to_sell.keys()))

    # ---- 2. 逐个市价卖出 ----
    logger.info("")
    logger.info("=" * 60)
    logger.info("【2】逐个市价卖出")
    logger.info("=" * 60)

    sold_count = 0
    sold_total_usdt = 0.0
    dust_count = 0
    failed_count = 0

    for ccy, amount in to_sell.items():
        symbol = f"{ccy}/USDT"
        try:
            # 检查交易对是否存在 + 获取价格
            try:
                ticker = await ccxt_inst.fetch_ticker(symbol)
            except Exception as exc:
                logger.warning("  %s: 交易对不存在或无法获取价格: %s", symbol, exc)
                # 尝试反向交易对 USDT/XXX(罕见)
                failed_count += 1
                continue

            price = float(ticker.get("last") or 0)
            if price <= 0:
                logger.warning("  %s: 价格为 0,跳过", symbol)
                failed_count += 1
                continue

            notional = amount * price
            logger.info(
                "  %s: amount=%s price=%s notional=%.4f USDT",
                symbol, amount, price, notional,
            )

            if notional < 1.0:
                logger.warning("  %s: notional=%.4f < 1 USDT (dust,OKX 最小下单金额 1 USDT),跳过", symbol, notional)
                dust_count += 1
                continue

            # 市价卖出
            try:
                order = await ccxt_inst.create_market_sell_order(symbol, amount)
                filled = float(order.get("filled", 0) or 0)
                cost = float(order.get("cost", 0) or 0)
                logger.info("  ✓ %s 卖出成功: filled=%s cost=%s USDT", symbol, filled, cost)
                sold_count += 1
                sold_total_usdt += cost
            except Exception as exc:
                # 可能是金额精度问题,尝试用 ccxt 的 amount_to_precision 重新计算
                try:
                    precision_amount = ccxt_inst.amount_to_precision(symbol, amount)
                    precision_amount = float(precision_amount)
                    if precision_amount > 0:
                        order = await ccxt_inst.create_market_sell_order(symbol, precision_amount)
                        filled = float(order.get("filled", 0) or 0)
                        cost = float(order.get("cost", 0) or 0)
                        logger.info("  ✓ %s 卖出成功(精度修正后): filled=%s cost=%s USDT", symbol, filled, cost)
                        sold_count += 1
                        sold_total_usdt += cost
                    else:
                        raise exc
                except Exception as exc2:
                    logger.error("  ✗ %s 卖出失败: %s", symbol, exc2)
                    failed_count += 1

        except Exception as exc:
            logger.error("  %s 查询/卖出失败: %s", symbol, exc)
            failed_count += 1

    logger.info("")
    logger.info("卖出统计: 成功=%d dust跳过=%d 失败=%d 总收入=%.4f USDT",
                sold_count, dust_count, failed_count, sold_total_usdt)

    # ---- 3. 验证最终余额 ----
    logger.info("")
    logger.info("=" * 60)
    logger.info("【3】验证最终余额(spot + swap)")
    logger.info("=" * 60)

    await asyncio.sleep(2)  # 等待订单结算

    for acct in ["spot", "swap"]:
        ccxt_inst.options["defaultType"] = acct
        raw = await ccxt_inst.fetch_balance({"type": acct})
        usdt_free = float(raw.get("USDT", {}).get("free", 0) or 0)
        usdt_total = float(raw.get("USDT", {}).get("total", 0) or 0)
        usdt_used = float(raw.get("USDT", {}).get("used", 0) or 0)
        # 非零币种
        total_dict = raw.get("total", {})
        nonzero = [ccy for ccy, amt in total_dict.items() if amt and float(amt) > 0]
        logger.info(
            "  %-6s: USDT free=%.4f used=%.4f total=%.4f | 非零币种(%d): %s",
            acct, usdt_free, usdt_used, usdt_total, len(nonzero), nonzero,
        )

    # 最终 swap 可用余额
    ccxt_inst.options["defaultType"] = "swap"
    raw = await ccxt_inst.fetch_balance({"type": "swap"})
    final_free = float(raw.get("USDT", {}).get("free", 0) or 0)
    logger.info("")
    if final_free > 5.0:
        logger.info("✓ swap 可用 USDT=%.4f,合约交易可正常进行", final_free)
    else:
        logger.warning("⚠ swap 可用 USDT=%.4f 仍较低,可能需要平掉部分合约持仓释放保证金", final_free)


if __name__ == "__main__":
    asyncio.run(main())
