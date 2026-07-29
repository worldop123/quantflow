"""v4 状态检查：交易员、持仓、余额"""
import asyncio
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, Position, PositionStatus
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        # 所有交易员
        r = await s.execute(select(Trader))
        traders = r.scalars().all()
        print("=== 所有交易员 ===")
        for t in traders:
            c = t.config or {}
            print(f"  [{t.name}] id={str(t.id)[:12]} ex={t.exchange.value} "
                  f"st={t.status.value} testnet={c.get('is_testnet',False)} "
                  f"tt={t.trade_type.value if t.trade_type else '?'}")

        # 运行中交易员
        running = [t for t in traders if t.status in (TraderStatus.running, TraderStatus.starting)]
        print(f"\n=== 运行中交易员: {len(running)} ===")

        # Open positions
        r = await s.execute(select(Position).where(Position.status == PositionStatus.open))
        positions = r.scalars().all()
        print(f"\n=== 当前持仓: {len(positions)} ===")
        for p in positions:
            tid = str(p.trader_id)[:8] if p.trader_id else "None"
            print(f"  [{p.symbol}] side={p.side} amt={p.amount} entry={p.entry_price} "
                  f"ex={p.exchange.value} tid={tid} unreal={p.unrealized_pnl} "
                  f"mode={p.protection_mode}")

        # Orphan positions
        r = await s.execute(select(Position).where(
            Position.status == PositionStatus.open,
            Position.trader_id.is_(None)
        ))
        orphans = r.scalars().all()
        print(f"\n=== 孤儿持仓(trader_id=None): {len(orphans)} ===")
        for p in orphans:
            print(f"  [{p.symbol}] side={p.side} amt={p.amount} ex={p.exchange.value}")

        # 有重复 symbol 的持仓
        from sqlalchemy import func
        r = await s.execute(
            select(Position.symbol, func.count().label("cnt"))
            .where(Position.status == PositionStatus.open)
            .group_by(Position.symbol)
            .having(func.count() > 1)
        )
        dupes = r.all()
        print(f"\n=== 重复 symbol 持仓: {len(dupes)} ===")
        for row in dupes:
            print(f"  {row[0]}: {row[1]} 条")

asyncio.run(main())