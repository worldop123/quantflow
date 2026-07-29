"""检查当前开仓 + 清除 crypto_filter 缓存 + 验证修复效果。"""
import asyncio
from sqlalchemy import select, desc
from common.db import AsyncSessionLocal
from common.models import Position as P, PositionStatus, Trader
from common.crypto_filter import is_crypto_symbol, invalidate_cache, get_crypto_bases


async def main():
    # 1) 清除缓存,强制重新加载(只用 spot)
    invalidate_cache()
    bases = await get_crypto_bases()
    print(f"=== crypto_filter 缓存已清除,重新加载: {len(bases)} 个 base (spot only) ===")

    # 2) 验证关键 symbol
    print()
    print("=== 过滤器验证 ===")
    test = [
        "CRWD/USDT:USDT", "RESOLV/USDT:USDT", "JNJ/USDT:USDT", "ADBE/USDT:USDT",
        "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT", "ATOM/USDT:USDT",
        "1000000MOG/USDT:USDT", "1INCH/USDT:USDT", "ASTER/USDT:USDT",
        "APE/USDT:USDT", "AAVE/USDT:USDT", "0G/USDT:USDT",
    ]
    for s in test:
        ok = await is_crypto_symbol(s)
        flag = "OK" if ok else "BLOCKED"
        print(f"  {s:<24} is_crypto={ok:<6} [{flag}]")

    # 3) 当前开仓
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(P, Trader).join(Trader, P.trader_id == Trader.id, isouter=True)
            .where(P.status == PositionStatus.open).order_by(desc(P.opened_at))
        )
        print()
        print("=== 当前开仓(实盘) ===")
        print(f"{'ex':<8} {'symbol':<22} {'side':<6} {'entry':>12} {'amt':>10} {'lev':>3} {'crypto?':<8}")
        any_stock = False
        for p, t in r.all():
            tn = bool((t.config or {}).get("is_testnet")) if t else False
            if tn:
                continue
            ok = await is_crypto_symbol(p.symbol)
            if not ok:
                any_stock = True
            print(f"{p.exchange.value:<8} {p.symbol:<22} {(p.side or ''):<6} {float(p.entry_price or 0):>12.6f} {float(p.amount or 0):>10.4f} {int(p.leverage or 0):>3} {'YES' if ok else 'NO!!!':<8}")
        if any_stock:
            print("\n*** 警告: 仍有股票持仓! 需立即关闭 ***")
        else:
            print("\n*** 所有开仓均为加密币,无股票 ***")


asyncio.run(main())
