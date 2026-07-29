"""Check full system status: traders, positions, PnL."""
import asyncio
import sys
sys.path.insert(0, '/app')

from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, Position, PositionStatus, DecisionLog


async def check():
    async with AsyncSessionLocal() as s:
        # Traders
        r = await s.execute(
            select(Trader).where(Trader.status.notin_(["stopped"]))
        )
        traders = r.scalars().all()
        print("=== ACTIVE TRADERS ===")
        for t in traders:
            is_testnet = t.config.get("is_testnet", False) if t.config else False
            syms = t.symbols[:3] if t.symbols else ["ALL"]
            print(
                f"  [{t.name}] id={t.id} exchange={t.exchange} "
                f"type={t.trade_type} status={t.status} "
                f"testnet={is_testnet} capital={t.capital_usd} "
                f"symbols={syms}..."
            )

        # Positions
        r2 = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        positions = r2.scalars().all()
        print(f"\n=== POSITIONS ({len(positions)}) ===")
        total_pnl = 0.0
        for p in positions:
            pnl = float(p.unrealized_pnl or 0)
            total_pnl += pnl
            # Get trader info
            rt = await s.execute(
                select(Trader).where(Trader.id == p.trader_id)
            )
            trader = rt.scalar_one_or_none()
            tname = trader.name if trader else "UNKNOWN"
            is_testnet = trader.config.get("is_testnet", False) if trader and trader.config else "?"
            print(
                f"  [{p.symbol}] {p.side} amt={p.amount} "
                f"entry={p.entry_price} pnl={pnl:.4f} status={p.status} "
                f"trader={tname} testnet={is_testnet}"
            )
        print(f"\nTotal unrealized PnL: {total_pnl:.4f} USDT")

        # Recent decisions
        r3 = await s.execute(
            select(DecisionLog)
            .order_by(DecisionLog.id.desc())
            .limit(10)
        )
        decisions = r3.scalars().all()
        print(f"\n=== RECENT DECISIONS ({len(decisions)}) ===")
        for d in decisions:
            reason_attr = getattr(d, 'reason', None) or getattr(d, 'decision_reason', None) or "N/A"
            reason = str(reason_attr)[:80]
            print(
                f"  action={d.action} {d.symbol} side={d.side} "
                f"conf={d.confidence} model={d.model} "
                f"reason={reason}"
            )


asyncio.run(check())