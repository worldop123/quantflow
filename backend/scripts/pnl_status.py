"""一次性查询实盘 P&L 状态 + 最近平仓记录。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import desc, func, select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Position, PositionStatus, Trader


async def main() -> None:
    async with AsyncSessionLocal() as session:
        # 汇总
        stmt = (
            select(
                Trader.exchange,
                Position.status,
                func.count(Position.id).label("cnt"),
                func.coalesce(func.sum(Position.realized_pnl), 0).label("realized"),
                func.coalesce(func.sum(Position.unrealized_pnl), 0).label("unrealized"),
            )
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False))
            .group_by(Trader.exchange, Position.status)
            .order_by(Trader.exchange, Position.status)
        )
        rows = (await session.execute(stmt)).all()

        net = 0.0
        now = datetime.now(tz=timezone.utc).strftime("%H:%M:%S UTC")
        print(f"\n=== {now} ===")
        for r in rows:
            ex, st, cnt, real, unreal = r
            real_f = float(real or 0)
            unreal_f = float(unreal or 0)
            if st == PositionStatus.closed:
                net += real_f
            elif st == PositionStatus.open:
                net += unreal_f
            print(
                f"  {ex:<8} {st.value:<8} cnt={cnt:>3}  "
                f"real={real_f:+.4f}  unreal={unreal_f:+.4f}"
            )
        print(f"  NET = {net:+.4f} USDT  distance to +200 = {200 - net:+.4f}")

        # 最近 2h 平仓
        since = datetime.now(tz=timezone.utc) - timedelta(hours=2)
        q = (
            select(Position, Trader.exchange)
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.closed_at >= since)
            .order_by(desc(Position.closed_at))
            .limit(20)
        )
        closed = (await session.execute(q)).all()
        print(f"\n--- 最近 {len(closed)} 笔平仓(近2h) ---")
        total_real = 0.0
        win = 0
        for p, ex in closed:
            rp = float(p.realized_pnl or 0)
            total_real += rp
            if rp >= 0:
                win += 1
            flag = "✅" if rp >= 0 else "❌"
            closed_at = p.closed_at.strftime("%H:%M:%S") if p.closed_at else "-"
            ghost = "G" if p.is_ghost else " "
            print(
                f"  {flag}{ghost} {ex:<7} {p.symbol:<22} pnl={rp:+.4f}  "
                f"closed={closed_at}"
            )
        if closed:
            rate = win / len(closed) * 100
            print(
                f"  小计: {len(closed)} 笔  胜率={rate:.1f}%  "
                f"累计 realized={total_real:+.4f}"
            )


if __name__ == "__main__":
    asyncio.run(main())
