"""诊断脚本:查询 OKX / Binance 实盘账户在各个账户类型(资金账户/现货/合约)的 USDT 余额。

目的:定位"insufficient balance/margin"根因 —— 用户称 OKX 有 21 USDT、Binance 有 19 USDT,
但下单全部因余额不足被拒。最可能的原因:USDT 停留在资金账户(赚钱账户),未划转到现货/合约账户。

用法:
    docker exec -e PYTHONPATH=/app -e OKX_LIVE_API_KEY=... -e OKX_LIVE_API_SECRET=... \
        -e OKX_LIVE_PASSPHRASE=... -e BINANCE_LIVE_API_KEY=... -e BINANCE_LIVE_API_SECRET=... \
        cc-backend uv run python scripts/check_live_balances.py
"""

from __future__ import annotations

import asyncio
import os

import ccxt.async_support as ccxt


async def check_okx_live() -> None:
    """OKX 实盘:查询资金账户 / 现货 / 合约 三类账户的 USDT 余额。"""
    key = os.environ.get("OKX_LIVE_API_KEY", "")
    secret = os.environ.get("OKX_LIVE_API_SECRET", "")
    passphrase = os.environ.get("OKX_LIVE_PASSPHRASE", "")
    if not key or not secret:
        print("[OKX] 未配置 OKX_LIVE_API_KEY/SECRET,跳过")
        return

    inst = ccxt.okx({
        "apiKey": key,
        "secret": secret,
        "password": passphrase,
        "enableRateLimit": True,
    })
    try:
        print("\n========== OKX 实盘 ==========")
        for acct in ("funding", "spot", "swap"):
            try:
                bal = await inst.fetch_balance({"type": acct})
                usdt = bal.get("USDT", {})
                total = usdt.get("total", 0) or 0
                free = usdt.get("free", 0) or 0
                used = usdt.get("used", 0) or 0
                print(f"[OKX {acct:8s}] USDT total={total} free={free} used={used}")
                non_zero = {
                    k: v.get("total", 0)
                    for k, v in bal.get("total", {}).items()
                    if v and v.get("total", 0)
                }
                if non_zero and acct != "funding":
                    print(f"           其他非零资产: {non_zero}")
            except Exception as e:  # noqa: BLE001
                print(f"[OKX {acct:8s}] 查询失败: {e}")
    finally:
        await inst.close()


async def check_binance_live() -> None:
    """Binance 实盘:查询现货 / U本位合约 / 资金账户 余额。"""
    key = os.environ.get("BINANCE_LIVE_API_KEY", "")
    secret = os.environ.get("BINANCE_LIVE_API_SECRET", "")
    if not key or not secret:
        print("[Binance] 未配置 BINANCE_LIVE_API_KEY/SECRET,跳过")
        return

    inst = ccxt.binance({
        "apiKey": key,
        "secret": secret,
        "enableRateLimit": True,
    })
    try:
        print("\n========== Binance 实盘 ==========")
        # 现货
        try:
            bal = await inst.fetch_balance({"type": "spot"})
            usdt = bal.get("USDT", {})
            print(f"[Binance spot    ] USDT total={usdt.get('total', 0)} free={usdt.get('free', 0)} used={usdt.get('used', 0)}")
            non_zero = {
                k: v.get("total", 0)
                for k, v in bal.get("total", {}).items()
                if v and v.get("total", 0)
            }
            if non_zero:
                print(f"           其他非零资产: {non_zero}")
        except Exception as e:  # noqa: BLE001
            print(f"[Binance spot    ] 查询失败: {e}")

        # U本位合约(USDT-M Futures)
        try:
            bal = await inst.fetch_balance({"type": "swap"})
            usdt = bal.get("USDT", {})
            print(f"[Binance swap    ] USDT total={usdt.get('total', 0)} free={usdt.get('free', 0)} used={usdt.get('used', 0)}")
            non_zero = {
                k: v.get("total", 0)
                for k, v in bal.get("total", {}).items()
                if v and v.get("total", 0)
            }
            if non_zero:
                print(f"           其他非零资产: {non_zero}")
        except Exception as e:  # noqa: BLE001
            print(f"[Binance swap    ] 查询失败: {e}")

        # 资金账户(funding wallet)
        try:
            funding = await inst.fetch_funding_wallet()
            print(f"[Binance funding ] {funding}")
        except Exception as e:  # noqa: BLE001
            print(f"[Binance funding ] 查询失败: {e}")
    finally:
        await inst.close()


async def main() -> None:
    await check_okx_live()
    await check_binance_live()


if __name__ == "__main__":
    asyncio.run(main())
