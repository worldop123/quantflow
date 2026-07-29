"""快速检查实盘 P&L 快照。"""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader


async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id)
            .where(Position.status.in_([PositionStatus.open, PositionStatus.closed]))
        )
        by_ex = {}
        for p, t in r.all():
            cfg = t.config or {}
            if cfg.get("is_testnet"):
                continue
            ex = p.exchange.value
            d = by_ex.setdefault(ex, {"r": 0.0, "u": 0.0, "n": 0, "w": 0})
            if p.status == PositionStatus.closed:
                d["r"] += float(p.realized_pnl or 0)
                d["n"] += 1
                if float(p.realized_pnl or 0) > 0:
                    d["w"] += 1
            else:
                d["u"] += float(p.unrealized_pnl or 0)

        total = 0.0
        for ex in sorted(by_ex.keys()):
            d = by_ex[ex]
            total_ex = d["r"] + d["u"]
            total += total_ex
            wr = d["w"] / d["n"] * 100 if d["n"] else 0
            print(f"{ex:<7} r={d['r']:+.4f} u={d['u']:+.4f} total={total_ex:+.4f} "
                  f"n={d['n']} wr={wr:.1f}%")
        print(f"TOTAL: {total:+.4f} USDT")
        print(f"目标: +200 USDT/交易所, 进度: Binance {by_ex.get('binance', {}).get('r', 0)+by_ex.get('binance', {}).get('u', 0):+.2f}/200, OKX {by_ex.get('okx', {}).get('r', 0)+by_ex.get('okx', {}).get('u', 0):+.2f}/200")


asyncio.run(main())