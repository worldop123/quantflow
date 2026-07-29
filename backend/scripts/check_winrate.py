"""检查实盘交易胜率与近期已平仓持仓。"""
from __future__ import annotations

import asyncio

from sqlalchemy import case, func, select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Position, PositionStatus, Trader


async def main() -> None:
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(
                Trader.exchange,
                func.count().label("n"),
                func.sum(
                    case((Position.realized_pnl > 0, 1), else_=0)
                ).label("wins"),
                func.sum(
                    case((Position.realized_pnl < 0, 1), else_=0)
                ).label("losses"),
                func.sum(
                    case((Position.realized_pnl == 0, 1), else_=0)
                ).label("flat"),
                func.sum(Position.realized_pnl).label("total_pnl"),
            )
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(
                ApiKey.is_testnet.is_(False),
                Position.status == PositionStatus.closed,
            )
            .group_by(Trader.exchange)
        )
        print("Win/Loss distribution (real, closed):")
        print(
            f"{'ex':<10} | {'total':>5} | {'wins':>5} | {'losses':>6} | "
            f"{'flat':>5} | {'win_rate':>8} | {'total_pnl':>10}"
        )
        print("-" * 70)
        for r in result.all():
            ex = r[0].value
            n = r[1]
            wins = r[2] or 0
            losses = r[3] or 0
            flat = r[4] or 0
            pnl = float(r[5] or 0)
            wr = (wins / n * 100) if n > 0 else 0
            print(
                f"{ex:<10} | {n:>5} | {wins:>5} | {losses:>6} | "
                f"{flat:>5} | {wr:>7.1f}% | {pnl:>+10.4f}"
            )

        result2 = await session.execute(
            select(
                Position.symbol,
                Position.exchange,
                Position.realized_pnl,
                Position.closed_at,
                Position.is_ghost,
            )
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(
                ApiKey.is_testnet.is_(False),
                Position.status == PositionStatus.closed,
            )
            .order_by(Position.closed_at.desc())
            .limit(15)
        )
        print(f"\nRecent 15 closed positions:")
        for r in result2.all():
            ts = r[3].strftime("%m-%d %H:%M") if r[3] else "?"
            print(
                f"  {ts} {r[1].value:<8} {r[0]:<22} "
                f"pnl={float(r[2] or 0):+.4f} ghost={r[4]}"
            )


if __name__ == "__main__":
    asyncio.run(main())
