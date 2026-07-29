"""暴力优化后的实时监控:每 30 秒采集 P&L 快照,追踪向 200U 目标进展。"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime

from sqlalchemy import select

from common.crypto_filter import is_crypto_symbol
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader

TARGET = 200.0
INTERVAL = 30  # 秒


def _bar(pct: float) -> str:
    filled = max(0, min(20, int(abs(pct) / 5)))
    ch = "█" if pct >= 0 else "░"
    return (ch * filled).ljust(20)


async def snapshot():
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id)
            .where(Position.status.in_([PositionStatus.open, PositionStatus.closed]))
        )
        by_ex = {}
        stock_alert = []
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
                if not await is_crypto_symbol(p.symbol):
                    stock_alert.append(f"{ex}:{p.symbol}")
        total = sum(d["r"] + d["u"] for d in by_ex.values())
        return total, by_ex, stock_alert


async def main():
    print("=== 暴力优化实时监控 ===")
    print(f"参数: 50x 杠杆, 40% 仓位, 2% TP, 0.5% SL, 8 并发, 5m K线")
    print(f"预期: 单笔盈利 $8.00, 盈亏平衡胜率 20%, 200U约需57笔")
    print(f"目标: 每交易所 +{TARGET} USDT\n")

    prev = None
    count = 0
    while True:
        net, by_ex, stock = await snapshot()
        delta = net - prev if prev is not None else 0
        prev = net
        count += 1

        parts = []
        for ex in sorted(by_ex.keys()):
            d = by_ex[ex]
            total_ex = d["r"] + d["u"]
            wr = d["w"] / d["n"] * 100 if d["n"] else 0
            pct = total_ex / TARGET * 100
            bar = _bar(pct)
            parts.append(
                f"{ex:<7} {bar} {total_ex:+.2f}/{TARGET} ({pct:+.1f}%)"
            )

        now = datetime.now().strftime("%H:%M:%S")
        print(f"[{count:>3}] {now} net={net:+.4f} Δ={delta:+.4f} | " +
              " | ".join(parts))

        if stock:
            print(f"  !!! 股票预警: {stock} !!!")

        await asyncio.sleep(INTERVAL)


if __name__ == "__main__":
    asyncio.run(main())