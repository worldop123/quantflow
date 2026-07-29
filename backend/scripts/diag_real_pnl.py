"""诊断实盘盈亏详情：胜率、单笔PnL、止损/止盈触发情况。"""
import asyncio
from common.db import AsyncSessionLocal
from common.models import Position, Trader, ApiKey, PositionStatus
from sqlalchemy import select, func, case


async def stats():
    async with AsyncSessionLocal() as s:
        # Win/loss stats by exchange (real only)
        q = (
            select(
                Trader.exchange,
                func.count().label("n"),
                func.sum(case((Position.realized_pnl > 0, 1), else_=0)).label("wins"),
                func.sum(case((Position.realized_pnl <= 0, 1), else_=0)).label("losses"),
                func.coalesce(func.sum(Position.realized_pnl), 0).label("total_pnl"),
                func.coalesce(func.avg(Position.realized_pnl), 0).label("avg_pnl"),
                func.coalesce(func.max(Position.realized_pnl), 0).label("best"),
                func.coalesce(func.min(Position.realized_pnl), 0).label("worst"),
            )
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.closed)
            .group_by(Trader.exchange)
        )
        rows = (await s.execute(q)).all()
        print("=== CLOSED POSITION STATS (real only) ===")
        gn = gw = gl = 0
        gpnl = 0.0
        for ex, n, w, l, tpnl, apnl, best, worst in rows:
            w, l, n = int(w or 0), int(l or 0), int(n or 0)
            tf = float(tpnl or 0)
            wr = w / n * 100 if n else 0
            print(
                f"  {ex.value:8} n={n:3} win={w:3} loss={l:3} "
                f"winrate={wr:5.1f}%  total={tf:+.4f} avg={float(apnl):+.4f} "
                f"best={float(best):+.4f} worst={float(worst):+.4f}"
            )
            gn += n
            gw += w
            gl += l
            gpnl += tf
        wr = gw / gn * 100 if gn else 0
        print(f"  {'TOTAL':8} n={gn:3} win={gw:3} loss={gl:3} winrate={wr:5.1f}%  total={gpnl:+.4f}")

        # Recent closed positions detail
        print("\n=== RECENT 15 CLOSED POSITIONS ===")
        q2 = (
            select(Position, Trader.exchange)
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.closed)
            .order_by(Position.closed_at.desc().nullslast())
            .limit(15)
        )
        rows2 = (await s.execute(q2)).all()
        for p, ex in rows2:
            rpnl = float(p.realized_pnl or 0)
            tag = "WIN " if rpnl > 0 else "LOSS"
            print(
                f"  {tag} {ex.value:8} {p.symbol:16} {p.side:5} "
                f"rpnl={rpnl:+.4f} entry={float(p.entry_price or 0):.4f} "
                f"close={float(p.current_price or 0):.4f} ghost={p.is_ghost}"
            )

        # Open positions unrealized total
        q3 = (
            select(
                func.coalesce(func.sum(Position.unrealized_pnl), 0).label("u"),
                func.count().label("n"),
            )
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.open)
        )
        r3 = (await s.execute(q3)).one()
        print(f"\n=== OPEN: {r3.n} positions, unrealized={float(r3.u):+.4f} ===")
        print(f"=== NET TOTAL = {gpnl + float(r3.u):+.4f} ===")


asyncio.run(stats())
