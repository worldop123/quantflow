"""实时监控实盘 P&L 变化,45 秒间隔。

检测:
- NET P&L 变化(实盘 only)
- 持仓数量变化(开仓/平仓事件)
- 输出简洁一行日志,便于追踪趋势
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy import func, select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Position, PositionStatus, Trader


async def snapshot() -> tuple[float, int, list[str]]:
    async with AsyncSessionLocal() as session:
        q = (
            select(
                Trader.exchange,
                Position.status,
                func.count().label("cnt"),
                func.coalesce(func.sum(Position.realized_pnl), 0).label("r"),
                func.coalesce(func.sum(Position.unrealized_pnl), 0).label("u"),
            )
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False))
            .group_by(Trader.exchange, Position.status)
        )
        rows = (await session.execute(q)).all()
        net = 0.0
        open_cnt = 0
        parts = []
        for ex, st, cnt, r, u in rows:
            r_f, u_f = float(r), float(u)
            if st == PositionStatus.closed:
                net += r_f
            elif st == PositionStatus.open:
                net += u_f
                open_cnt += cnt
            parts.append(f"{ex.value}:{st.value}={cnt}")
        return net, open_cnt, parts


async def main() -> None:
    prev_net: float | None = None
    prev_open = -1
    for i in range(1, 500):
        try:
            net, open_cnt, parts = await snapshot()
            now = datetime.now(tz=timezone.utc).strftime("%H:%M:%S")
            chg = ""
            if prev_net is not None:
                delta = net - prev_net
                if abs(delta) > 0.001:
                    chg = f" d={delta:+.4f}"
            alert = ""
            if prev_open >= 0 and open_cnt != prev_open:
                diff = open_cnt - prev_open
                alert = f" POS:{open_cnt}({'+'if diff>0 else ''}{diff}!)"
            joined = " ".join(parts)
            print(
                f"[{i}] {now} net={net:+.4f}{chg}{alert} | {joined}",
                flush=True,
            )
            prev_net = net
            prev_open = open_cnt
        except Exception as exc:
            print(f"[err] {exc}", flush=True)
        await asyncio.sleep(45)


if __name__ == "__main__":
    asyncio.run(main())
