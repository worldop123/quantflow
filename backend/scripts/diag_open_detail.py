"""诊断当前开仓详情：杠杆、保证金、入场价、盈亏百分比。"""
import asyncio
from common.db import AsyncSessionLocal
from common.models import Position, Trader, ApiKey, PositionStatus
from sqlalchemy import select


async def main():
    async with AsyncSessionLocal() as s:
        q = (
            select(Position, Trader.exchange, Trader.name)
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.open)
            .order_by(Position.opened_at)
        )
        rows = (await s.execute(q)).all()
        print(f"=== OPEN POSITIONS DETAIL ({len(rows)}) ===")
        for p, ex, name in rows:
            ep = float(p.entry_price or 0)
            cp = float(p.current_price or 0)
            amt = float(p.amount or 0)
            upnl = float(p.unrealized_pnl or 0)
            notional = ep * amt
            margin = float(getattr(p, "margin", 0) or 0)
            lev = float(getattr(p, "leverage", 0) or 0)
            if ep > 0 and cp > 0:
                pct = (cp - ep) / ep * 100
            else:
                pct = 0.0
            print(
                f"  {ex.value:8} {p.symbol:18} entry={ep:.6f} cur={cp:.6f} "
                f"pct={pct:+.2f}% amt={amt:.4f} notional={notional:.2f} "
                f"lev={lev} margin={margin:.4f} upnl={upnl:+.4f} "
                f"opened={p.opened_at.strftime('%H:%M') if p.opened_at else 'N/A'}"
            )


asyncio.run(main())
