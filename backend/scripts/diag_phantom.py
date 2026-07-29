"""调查 Binance 虚假暴利来源(RESOLV/CHZ/SPACE)+ 精确实盘 P&L。"""
import asyncio
from sqlalchemy import select, func, case
from common.db import AsyncSessionLocal
from common.models import Position as P, PositionStatus, Exchange, Trader


async def main():
    async with AsyncSessionLocal() as s:
        # 1) 查 RESOLV/CHZ/SPACE 的持仓详情(哪个 trader? testnet?)
        r = await s.execute(
            select(P, Trader).join(Trader, P.trader_id == Trader.id, isouter=True)
            .where(
                P.exchange == Exchange.binance,
                P.status == PositionStatus.closed,
                P.symbol.in_(["RESOLV/USDT:USDT", "CHZ/USDT:USDT", "SPACE/USDT:USDT"]),
            ).order_by(P.symbol, P.closed_at)
        )
        print("=== RESOLV/CHZ/SPACE 平仓详情 ===")
        print(f"{'symbol':<20} {'trader_name':<24} {'tn':<5} {'pnl':>10} {'entry':>12} {'exit':>12} {'amt':>10} {'lev':>3}")
        for p, t in r.all():
            cfg = (t.config or {}) if t else {}
            tn = cfg.get("is_testnet", False)
            print(f"{p.symbol:<20} {(t.name if t else '?'):<24} {str(tn):<5} {float(p.realized_pnl or 0):>+10.4f} {float(p.entry_price or 0):>12.6f} {float(p.current_price or 0):>12.6f} {float(p.amount or 0):>10.4f} {int(p.leverage or 0):>3}")

        # 2) 精确实盘 P&L(按 trader.config.is_testnet=False 过滤)
        r2 = await s.execute(
            select(
                P.exchange,
                func.count().label("n"),
                func.sum(case((P.realized_pnl > 0, 1), else_=0)).label("w"),
                func.sum(P.realized_pnl).label("r"),
                func.sum(P.unrealized_pnl).label("u"),
            ).join(Trader, P.trader_id == Trader.id, isouter=True)
            .where(P.status.in_([PositionStatus.open, PositionStatus.closed]))
            .group_by(P.exchange)
        )
        print()
        print("=== 按交易所(含 testnet,未过滤) ===")
        for ex, n, w, r, u in r2.all():
            wr = (w / n * 100) if n else 0
            print(f"{ex.value:<8} n={n:>4} win={w:>4} wr={wr:>5.1f}% realized={float(r or 0):>+10.4f} unrealized={float(u or 0):>+10.4f}")

        # 3) 逐 trader 统计(testnet 标注)
        r3 = await s.execute(
            select(Trader)
        )
        print()
        print("=== 逐 trader P&L ===")
        for t in r3.scalars():
            cfg = t.config or {}
            tn = cfg.get("is_testnet", False)
            r4 = await s.execute(
                select(
                    func.count().label("n"),
                    func.sum(case((P.realized_pnl > 0, 1), else_=0)).label("w"),
                    func.sum(P.realized_pnl).label("r"),
                    func.sum(P.unrealized_pnl).label("u"),
                ).where(P.trader_id == t.id)
            )
            n, w, r, u = r4.one()
            if n == 0:
                continue
            wr = (w / n * 100) if n else 0
            print(f"{(t.name or '?'):<28} tn={str(tn):<5} ex={t.exchange.value:<8} n={n:>4} win={w:>4} wr={wr:>5.1f}% r={float(r or 0):>+10.4f} u={float(u or 0):>+10.4f}")


asyncio.run(main())
