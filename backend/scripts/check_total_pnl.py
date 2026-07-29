"""查询累计已实现盈亏和当前总盈亏(已实现+未实现)。"""
import asyncio
from common.db import get_session_factory
from common.models import Position
from sqlalchemy import select


async def main():
    factory = get_session_factory()
    async with factory() as s:
        rows = (
            await s.execute(
                select(Position).where(
                    Position.status.in_(
                        ["closed", "closed_manual", "closed_sl", "closed_tp"]
                    )
                )
            )
        ).scalars().all()

        total_realized = sum(float(r.realized_pnl or 0) for r in rows)
        total_closed = len(rows)
        win = sum(1 for r in rows if float(r.realized_pnl or 0) > 0)
        loss = sum(1 for r in rows if float(r.realized_pnl or 0) < 0)
        print(f"[已平仓] 共 {total_closed} 笔, 胜={win} 负={loss}")
        print(f"[累计已实现盈亏] {total_realized:.4f} USDT")

        recent = sorted(
            rows, key=lambda x: x.closed_at or x.updated_at, reverse=True
        )[:8]
        print("\n[最近8笔平仓]")
        for r in recent:
            print(
                f"  {r.symbol:20s} side={r.side:5s} "
                f"pnl={float(r.realized_pnl or 0):+8.4f} "
                f"reason={r.close_reason or r.status} "
                f"closed_at={r.closed_at}"
            )

        open_rows = (
            await s.execute(select(Position).where(Position.status == "open"))
        ).scalars().all()
        print(f"\n[当前开仓] 共 {len(open_rows)} 笔")


asyncio.run(main())
