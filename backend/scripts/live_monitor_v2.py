"""实时盈亏监控 v2：每 30 秒快照，追踪新策略(TP=0.5% SL=0.8%)效果。"""
import asyncio
import sys
from datetime import datetime
from common.db import AsyncSessionLocal
from common.models import Position, Trader, ApiKey, PositionStatus
from sqlalchemy import select, func, case


async def snapshot():
    async with AsyncSessionLocal() as session:
        q = (
            select(
                Trader.exchange,
                Position.status,
                func.count().label("cnt"),
                func.coalesce(func.sum(Position.realized_pnl), 0).label("r"),
                func.coalesce(func.sum(Position.unrealized_pnl), 0).label("u"),
                func.sum(case((Position.realized_pnl > 0, 1), else_=0)).label("w"),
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
        by_ex = {}
        for ex, st, cnt, r, u, w in rows:
            r_f, u_f = float(r), float(u)
            wins = int(w or 0)
            if st == PositionStatus.closed:
                net += r_f
                d = by_ex.setdefault(ex.value, {"r": 0, "u": 0, "n": 0, "w": 0})
                d["r"] += r_f
                d["n"] += int(cnt)
                d["w"] += wins
            elif st == PositionStatus.open:
                net += u_f
                open_cnt += int(cnt)
                d = by_ex.setdefault(ex.value, {"r": 0, "u": 0, "n": 0, "w": 0})
                d["u"] += u_f
            parts.append(f"{ex.value}:{st.value}={int(cnt)}")
        return net, open_cnt, parts, by_ex


async def main():
    print("=== 实时盈亏监控 v2 (TP=0.5% SL=0.8% 入场=0.1%) ===")
    print("目标: 每交易所 +200 USDT")
    print()
    i = 0
    prev_net = 0.0
    while True:
        i += 1
        net, oc, parts, by_ex = await snapshot()
        now = datetime.now().strftime("%H:%M:%S")
        delta = net - prev_net
        ds = f"Δ={delta:+.4f}" if abs(delta) > 0.001 else ""
        print(f"[{i:4}] {now} net={net:+.4f} {ds} open={oc} | " + " ".join(parts))
        for ex, d in sorted(by_ex.items()):
            wr = d["w"] / d["n"] * 100 if d["n"] else 0
            print(f"       {ex:8} realized={d['r']:+.4f} unrealized={d['u']:+.4f} "
                  f"closed={d['n']} win={d['w']} winrate={wr:.1f}%")
        prev_net = net
        await asyncio.sleep(30)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
