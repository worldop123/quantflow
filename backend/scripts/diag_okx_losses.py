"""诊断 OKX 持续亏损根因 - 聚焦当前开仓是否还在交易股票。"""

import asyncio
from sqlalchemy import select, desc, func, case
from common.db import AsyncSessionLocal
from common.models import Position as P, PositionStatus, Exchange, Trader


async def main():
    async with AsyncSessionLocal() as s:
        # 1) 当前所有开仓(实盘)—— 最关键:看是否还在交易股票
        r4 = await s.execute(
            select(P, Trader).join(Trader, P.trader_id == Trader.id, isouter=True)
            .where(P.status == PositionStatus.open).order_by(desc(P.opened_at))
        )
        print("=== 当前开仓(实盘,最新在前) ===")
        print(f"{'ex':<8} {'symbol':<22} {'side':<6} {'entry':>12} {'amt':>10} {'sl':>12} {'tp':>12} {'lev':>3} {'opened':<20}")
        for p, t in r4.all():
            tn = bool((t.config or {}).get("is_testnet")) if t else False
            if tn:
                continue
            opened = p.opened_at.strftime("%m-%d %H:%M") if p.opened_at else ""
            print(f"{p.exchange.value:<8} {p.symbol:<22} {(p.side or ''):<6} {float(p.entry_price or 0):>12.6f} {float(p.amount or 0):>10.4f} {float(p.stop_loss_price or 0):>12.6f} {float(p.take_profit_price or 0):>12.6f} {int(p.leverage or 0):>3} {opened:<20}")

        # 2) OKX 按币种统计(用正确的 case 导入)
        r2 = await s.execute(
            select(
                P.symbol,
                func.count().label("n"),
                func.sum(case((P.realized_pnl > 0, 1), else_=0)).label("w"),
                func.sum(P.realized_pnl).label("pnl"),
            ).where(
                P.exchange == Exchange.okx,
                P.status == PositionStatus.closed,
            ).group_by(P.symbol)
        )
        rows = sorted(r2.all(), key=lambda x: float(x[3] or 0))
        print()
        print("=== OKX 按币种胜率(最亏在前) ===")
        print(f"{'symbol':<22} {'n':>4} {'win':>4} {'wr%':>6} {'pnl':>10}")
        for sym, n, w, pnl in rows:
            wr = (w / n * 100) if n else 0
            print(f"{sym:<22} {n:>4} {w:>4} {wr:>5.1f}% {float(pnl or 0):>+10.4f}")

        # 3) Binance 按币种
        r3 = await s.execute(
            select(
                P.symbol,
                func.count().label("n"),
                func.sum(case((P.realized_pnl > 0, 1), else_=0)).label("w"),
                func.sum(P.realized_pnl).label("pnl"),
            ).where(
                P.exchange == Exchange.binance,
                P.status == PositionStatus.closed,
            ).group_by(P.symbol)
        )
        brows = sorted(r3.all(), key=lambda x: float(x[3] or 0))
        print()
        print("=== Binance 按币种胜率(最亏在前) ===")
        print(f"{'symbol':<22} {'n':>4} {'win':>4} {'wr%':>6} {'pnl':>10}")
        for sym, n, w, pnl in brows:
            wr = (w / n * 100) if n else 0
            print(f"{sym:<22} {n:>4} {w:>4} {wr:>5.1f}% {float(pnl or 0):>+10.4f}")

        # 4) OKX 多空胜率
        r5 = await s.execute(
            select(
                P.side,
                func.count().label("n"),
                func.sum(case((P.realized_pnl > 0, 1), else_=0)).label("w"),
                func.sum(P.realized_pnl).label("pnl"),
            ).where(
                P.exchange == Exchange.okx,
                P.status == PositionStatus.closed,
            ).group_by(P.side)
        )
        print()
        print("=== OKX 多空胜率对比 ===")
        for side, n, w, pnl in r5.all():
            wr = (w / n * 100) if n else 0
            print(f"{(side or 'NULL'):<8} n={n:>3} win={w:>3} wr={wr:>5.1f}% pnl={float(pnl or 0):>+10.4f}")

        # 5) 检查 crypto_filter 是否把这些股票判为非加密
        from common.crypto_filter import is_crypto_symbol
        print()
        print("=== crypto_filter 验证(当前开仓 + 已知股票) ===")
        test_symbols = ["JNJ/USDT:USDT", "SNOW/USDT:USDT", "ADBE/USDT:USDT", "AMD/USDT:USDT",
                        "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT", "APE/USDT:USDT"]
        for sym in test_symbols:
            ok = await is_crypto_symbol(sym)
            print(f"{sym:<20} is_crypto={ok}")


asyncio.run(main())
