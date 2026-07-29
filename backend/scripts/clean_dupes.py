"""清理重复持仓：保留有 trader_id 的，删除重复的孤儿(trader_id=None)"""
import asyncio, sys
sys.path.insert(0, '/app')
from datetime import datetime, timezone
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus
from sqlalchemy import select, func, delete, and_

async def main():
    async with AsyncSessionLocal() as s:
        # 1. 找出重复的 symbol (同一 exchange + symbol 有多个 open 持仓)
        r = await s.execute(
            select(Position.exchange, Position.symbol, func.count().label("cnt"))
            .where(Position.status == PositionStatus.open)
            .group_by(Position.exchange, Position.symbol)
            .having(func.count() > 1)
        )
        dupes = r.all()
        print(f"重复 symbol 持仓: {len(dupes)} 组")
        
        deleted = 0
        for row in dupes:
            ex = row[0]
            sym = row[1]
            cnt = row[2]
            
            # 查该 symbol 的所有 open 持仓
            r2 = await s.execute(
                select(Position).where(
                    Position.status == PositionStatus.open,
                    Position.exchange == ex,
                    Position.symbol == sym,
                )
            )
            positions = r2.scalars().all()
            
            # 分组：有 trader_id 的 vs 孤儿
            managed = [p for p in positions if p.trader_id is not None]
            orphans = [p for p in positions if p.trader_id is None]
            
            print(f"  [{sym}] ex={ex.value} total={len(positions)} managed={len(managed)} orphan={len(orphans)}")
            
            if managed and orphans:
                # 保留有 trader_id 的，删除孤儿
                for p in orphans:
                    print(f"    删除孤儿: id={str(p.id)[:8]} trader_id=None amt={p.amount} entry={p.entry_price}")
                    await s.delete(p)
                    deleted += 1
            elif len(managed) > 1:
                # 多个有 trader_id 的重复（保留最新的）
                managed.sort(key=lambda p: p.created_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
                for p in managed[1:]:
                    print(f"    删除旧重复: id={str(p.id)[:8]} trader_id={str(p.trader_id)[:8]}")
                    await s.delete(p)
                    deleted += 1
            elif len(orphans) > 1:
                # 多个孤儿重复（保留一个）
                for p in orphans[1:]:
                    print(f"    删除孤儿重复: id={str(p.id)[:8]}")
                    await s.delete(p)
                    deleted += 1
        
        await s.commit()
        print(f"\n总计删除: {deleted} 条重复持仓")
        
        # 2. 再检查是否还有孤儿
        r = await s.execute(
            select(Position).where(
                Position.status == PositionStatus.open,
                Position.trader_id.is_(None)
            )
        )
        remaining = r.scalars().all()
        print(f"\n剩余孤儿持仓: {len(remaining)}")
        for p in remaining:
            print(f"  [{p.symbol}] side={p.side} amt={p.amount} ex={p.exchange.value}")

asyncio.run(main())