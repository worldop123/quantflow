"""快速查询两个交易所(OKX + Binance)的实时持仓和余额,评估盈亏风险。"""

from __future__ import annotations

import asyncio
import logging
import uuid

from execution.connection_manager import get_connection_manager
from common.models import Exchange
from execution.exchange_adapter import TradeType

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("check")

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")


async def check_exchange(exchange_name: str, exchange: Exchange):
    cm = get_connection_manager()
    conn = await cm.get_connection(TENANT_ID, exchange, is_testnet=False)
    ccxt_inst = conn.adapter._ccxt

    # 余额
    ccxt_inst.options["defaultType"] = "swap"
    raw_bal = await ccxt_inst.fetch_balance({"type": "swap"})
    usdt_free = float(raw_bal.get("USDT", {}).get("free", 0) or 0)
    usdt_used = float(raw_bal.get("USDT", {}).get("used", 0) or 0)
    usdt_total = float(raw_bal.get("USDT", {}).get("total", 0) or 0)

    logger.info("=" * 50)
    logger.info("%s 余额: USDT free=%.4f used=%.4f total=%.4f",
                exchange_name, usdt_free, usdt_used, usdt_total)

    # 持仓
    positions = await ccxt_inst.fetch_positions()
    total_pnl = 0.0
    for p in positions:
        sym = p.get("symbol", "")
        side = p.get("side") or ""
        contracts = float(p.get("contracts") or 0)
        entry = float(p.get("entryPrice") or 0)
        mark = float(p.get("markPrice") or 0)
        upnl = float(p.get("unrealizedPnl") or 0)
        lev = p.get("leverage") or ""
        margin = float(p.get("collateral") or 0)
        liq = p.get("liquidationPrice")

        if contracts == 0:
            continue

        pnl_pct = (upnl / margin * 100) if margin > 0 else 0
        total_pnl += upnl
        logger.info(
            "  %s: side=%s contracts=%s entry=%s mark=%s upnl=%.4f USDT (%.1f%%) "
            "lev=%s margin=%.4f liq=%s",
            sym, side, contracts, entry, mark, upnl, pnl_pct, lev, margin, liq,
        )

    logger.info("%s 总未实现盈亏: %.4f USDT", exchange_name, total_pnl)
    logger.info("")


async def main():
    await check_exchange("OKX", Exchange.okx)
    await check_exchange("Binance", Exchange.binance)


if __name__ == "__main__":
    asyncio.run(main())
