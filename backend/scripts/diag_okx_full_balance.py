"""全面诊断 OKX 余额 —— 检查所有账户类型和所有币种。

OKX 账户体系:
1. 资金账户(Funding) - 充值/提现/转账的默认账户
2. 币币账户(Spot/Trading) - 现货交易
3. 合约账户(Swap/Futures) - 合约交易
4. 期权账户(Options)

资金在资金账户不会自动划转到交易账户,需要手动划转。
之前的诊断只查了 spot 和 swap,可能遗漏了 funding 账户的余额。
"""
import asyncio
import logging
import uuid

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Exchange
from execution.connection_manager import get_connection_manager

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")


async def check_okx_all_balances():
    """检查 OKX 所有账户类型的所有币种余额。"""
    cm = get_connection_manager()
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ApiKey).where(
                ApiKey.tenant_id == TENANT_ID,
                ApiKey.exchange == Exchange.okx,
            )
        )
        keys = result.scalars().all()

    for key in keys:
        label = f"OKX(testnet={key.is_testnet})"
        try:
            conn = await cm.get_connection(TENANT_ID, Exchange.okx, key.is_testnet)
            ccxt_inst = conn.adapter._ccxt

            # 1. 查资金账户(Funding)
            try:
                funding = await ccxt_inst.fetch_balance({"type": "funding"})
                non_zero = {
                    k: v for k, v in funding.get("total", {}).items()
                    if v and float(v) > 0.000001
                }
                logger.info("[%s] 资金账户(Funding)非零币种: %s", label, non_zero or "无")
                if not non_zero:
                    # 打印全部看结构
                    logger.info("[%s] 资金账户全部: %s", label, funding.get("total"))
            except Exception as exc:
                logger.warning("[%s] 资金账户查询失败: %s", label, exc)

            # 2. 查币币账户(Spot/Trading)
            try:
                spot = await ccxt_inst.fetch_balance({"type": "spot"})
                non_zero = {
                    k: v for k, v in spot.get("total", {}).items()
                    if v and float(v) > 0.000001
                }
                logger.info("[%s] 币币账户(Spot)非零币种: %s", label, non_zero or "无")
            except Exception as exc:
                logger.warning("[%s] 币币账户查询失败: %s", label, exc)

            # 3. 查合约账户(Swap/Futures)
            try:
                swap = await ccxt_inst.fetch_balance({"type": "swap"})
                non_zero = {
                    k: v for k, v in swap.get("total", {}).items()
                    if v and float(v) > 0.000001
                }
                logger.info("[%s] 合约账户(Swap)非零币种: %s", label, non_zero or "无")
                # 打印 USDT 详情
                usdt = swap.get("USDT", {})
                logger.info(
                    "[%s] 合约账户 USDT 详情: total=%s free=%s used=%s",
                    label, usdt.get("total"), usdt.get("free"), usdt.get("used"),
                )
            except Exception as exc:
                logger.warning("[%s] 合约账户查询失败: %s", label, exc)

            # 4. 查期权账户(Options)
            try:
                opt = await ccxt_inst.fetch_balance({"type": "option"})
                non_zero = {
                    k: v for k, v in opt.get("total", {}).items()
                    if v and float(v) > 0.000001
                }
                logger.info("[%s] 期权账户(Option)非零币种: %s", label, non_zero or "无")
            except Exception as exc:
                logger.warning("[%s] 期权账户查询失败: %s", label, exc)

            # 5. 直接调用 OKX 原生 API 查账户余额(绕过 ccxt 封装)
            try:
                # OKX 私有接口:GET /api/v5/account/balance
                raw = await ccxt_inst.private_get_account_balance()
                if "data" in raw and raw["data"]:
                    details = raw["data"][0].get("details", [])
                    non_zero_details = [
                        d for d in details
                        if float(d.get("eq", 0) or 0) > 0.000001
                    ]
                    logger.info(
                        "[%s] OKX 原生 API 账户余额(非零): %d 个币种",
                        label, len(non_zero_details),
                    )
                    for d in non_zero_details:
                        logger.info(
                            "  -> ccy=%s eq=%s cashBal=%s availBal=%s frozenBal=%s",
                            d.get("ccy"), d.get("eq"), d.get("cashBal"),
                            d.get("availBal"), d.get("frozenBal"),
                        )
                    # 账户级别信息
                    acct = raw["data"][0]
                    logger.info(
                        "[%s] 账户总览: totalEq=%s isoEq=%s adjEq=%s imr=%s mmr=%s mgnRatio=%s",
                        label, acct.get("totalEq"), acct.get("isoEq"),
                        acct.get("adjEq"), acct.get("imr"), acct.get("mmr"),
                        acct.get("mgnRatio"),
                    )
                else:
                    logger.warning("[%s] OKX 原生 API 无数据: %s", label, raw)
            except Exception as exc:
                logger.warning("[%s] OKX 原生 API 查询失败: %s", label, exc)

            # 6. 查资金账户(原生 API)
            try:
                raw_funding = await ccxt_inst.private_get_asset_balances()
                if "data" in raw_funding and raw_funding["data"]:
                    non_zero_f = [
                        d for d in raw_funding["data"]
                        if float(d.get("bal", 0) or 0) > 0.000001
                    ]
                    logger.info(
                        "[%s] OKX 资金账户(原生)非零: %d 个币种", label, len(non_zero_f),
                    )
                    for d in non_zero_f:
                        logger.info(
                            "  -> ccy=%s bal=%s available=%s frozen=%s",
                            d.get("ccy"), d.get("bal"),
                            d.get("available"), d.get("frozen"),
                        )
                else:
                    logger.info("[%s] OKX 资金账户(原生)无数据或为空", label)
            except Exception as exc:
                logger.warning("[%s] OKX 资金账户原生查询失败: %s", label, exc)

            # 7. 查最近资产变动流水(最近 10 条)
            try:
                bills = await ccxt_inst.private_get_asset_bills({"limit": "10"})
                if "data" in bills and bills["data"]:
                    logger.info("[%s] OKX 最近资产流水(%d 条):", label, len(bills["data"]))
                    for b in bills["data"][:10]:
                        logger.info(
                            "  -> %s ccy=%s amt=%s type=%s(%s) balChg=%s",
                            b.get("ts"), b.get("ccy"), b.get("amt"),
                            b.get("type"), b.get("subType"),
                            b.get("balChg"),
                        )
            except Exception as exc:
                logger.warning("[%s] OKX 资产流水查询失败: %s", label, exc)

        except Exception as exc:
            logger.error("[%s] 连接失败: %s", label, exc)


async def main():
    logger.info("=" * 60)
    logger.info("OKX 余额全面诊断")
    logger.info("=" * 60)
    await check_okx_all_balances()
    logger.info("=" * 60)
    logger.info("诊断完成")
    logger.info("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
