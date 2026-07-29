"""查询 OKX 各账户余额,划转 USDT 到 swap(合约)账户。

2026-07-28:OKX 合约报 51008 "Insufficient USDT margin in account",
根因是卖出现货得到的 USDT 在 spot 账户,需划转到 swap 账户才能用于合约交易。

通过应用的 ConnectionManager 获取已认证连接(复用 DB/Redis 中的 API Key)。
"""

from __future__ import annotations

import asyncio
import logging
import uuid

from execution.connection_manager import get_connection_manager
from common.models import Exchange

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("transfer_okx")

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")

# OKX 账户类型
ACCOUNT_TYPES = ["funding", "spot", "swap"]


async def main() -> None:
    cm = get_connection_manager()
    conn = await cm.get_connection(TENANT_ID, Exchange.okx, is_testnet=False)
    ccxt_inst = conn.adapter._ccxt

    # ---- 1. 查询各账户余额 ----
    logger.info("=" * 60)
    logger.info("【1】查询 OKX 各账户余额")
    logger.info("=" * 60)

    balances: dict[str, float] = {}
    for acct in ACCOUNT_TYPES:
        try:
            ccxt_inst.options["defaultType"] = acct
            raw = await ccxt_inst.fetch_balance({"type": acct})
            usdt_free = float(raw.get("USDT", {}).get("free", 0) or 0)
            usdt_total = float(raw.get("USDT", {}).get("total", 0) or 0)
            balances[acct] = usdt_free
            # 列出所有非零币种
            total = raw.get("total", {})
            nonzero = {ccy: float(amt) for ccy, amt in total.items() if amt and float(amt) > 0}
            logger.info(
                "  %-10s: USDT free=%.4f total=%.4f | 非零币种(%d): %s",
                acct, usdt_free, usdt_total, len(nonzero),
                list(nonzero.keys()) if nonzero else "无",
            )
        except Exception as exc:
            logger.warning("  查询 %s 账户失败: %s", acct, exc)
            balances[acct] = 0.0

    # ---- 2. 划转 USDT 到 swap 账户 ----
    logger.info("")
    logger.info("=" * 60)
    logger.info("【2】划转 USDT 到 swap(合约)账户")
    logger.info("=" * 60)

    spot_usdt = balances.get("spot", 0.0)
    funding_usdt = balances.get("funding", 0.0)
    swap_usdt = balances.get("swap", 0.0)

    logger.info("当前: swap=%.4f spot=%.4f funding=%.4f", swap_usdt, spot_usdt, funding_usdt)

    transferred = 0.0

    # spot -> swap
    if spot_usdt > 0.01:
        logger.info("划转 spot -> swap: %.4f USDT", spot_usdt)
        try:
            await ccxt_inst.transfer("USDT", spot_usdt, "spot", "swap")
            logger.info("  ✓ spot -> swap 成功: %.4f USDT", spot_usdt)
            transferred += spot_usdt
        except Exception as exc:
            logger.warning("  ccxt transfer 失败,尝试原生 API: %s", exc)
            try:
                await ccxt_inst.private_post_account_transfer({
                    "ccy": "USDT",
                    "amt": str(spot_usdt),
                    "from": "1",  # spot
                    "to": "3",     # swap
                    "type": "0",   # 内部划转
                })
                logger.info("  ✓ 原生 API spot -> swap 成功: %.4f USDT", spot_usdt)
                transferred += spot_usdt
            except Exception as exc2:
                logger.error("  ✗ 原生 API 也失败: %s", exc2)
    else:
        logger.info("spot 账户无 USDT(%.4f)", spot_usdt)

    # funding -> swap
    if funding_usdt > 0.01:
        logger.info("划转 funding -> swap: %.4f USDT", funding_usdt)
        try:
            await ccxt_inst.transfer("USDT", funding_usdt, "funding", "swap")
            logger.info("  ✓ funding -> swap 成功: %.4f USDT", funding_usdt)
            transferred += funding_usdt
        except Exception as exc:
            logger.warning("  funding->swap 失败,尝试 funding->spot->swap: %s", exc)
            try:
                await ccxt_inst.transfer("USDT", funding_usdt, "funding", "spot")
                await ccxt_inst.transfer("USDT", funding_usdt, "spot", "swap")
                logger.info("  ✓ funding->spot->swap 成功: %.4f USDT", funding_usdt)
                transferred += funding_usdt
            except Exception as exc2:
                logger.error("  ✗ funding 划转失败: %s", exc2)
    else:
        logger.info("funding 账户无 USDT(%.4f)", funding_usdt)

    if transferred > 0:
        logger.info("总划转: %.4f USDT -> swap", transferred)
    else:
        logger.info("无需划转")

    # ---- 3. 验证 swap 最终余额 ----
    logger.info("")
    logger.info("=" * 60)
    logger.info("【3】验证 swap 账户最终余额")
    logger.info("=" * 60)

    await asyncio.sleep(1)
    ccxt_inst.options["defaultType"] = "swap"
    raw = await ccxt_inst.fetch_balance({"type": "swap"})
    final_free = float(raw.get("USDT", {}).get("free", 0) or 0)
    final_total = float(raw.get("USDT", {}).get("total", 0) or 0)
    logger.info("swap 最终: USDT free=%.4f total=%.4f", final_free, final_total)

    if final_free > 1.0:
        logger.info("✓ swap 余额充足,合约交易可正常进行")
    else:
        logger.warning("⚠ swap 余额仍不足(%.4f),请检查其他账户", final_free)

    # 关闭连接
    await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
