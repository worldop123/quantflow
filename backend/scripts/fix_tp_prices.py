"""更新现有持仓的 take_profit_price 到 1.5%（原 4%），配合新微利止盈 0.5%。"""
import asyncio
from common.db import AsyncSessionLocal
from common.models import Position, Trader, ApiKey, PositionStatus
from sqlalchemy import select, update


async def main():
    async with AsyncSessionLocal() as session:
        q = (
            select(Position, Trader.exchange)
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.open)
        )
        rows = (await session.execute(q)).all()
        updated = 0
        for p, ex in rows:
            ep = float(p.entry_price or 0)
            if ep <= 0:
                continue
            # 新止盈：入场价 + 1.5%（硬止盈，微利止盈 0.5% 由 local_stop_monitor 处理）
            new_tp = ep * (1 + 0.015)
            old_tp = float(p.take_profit_price or 0)
            # 只降低，不提高（收紧止盈线）
            if old_tp <= 0 or new_tp < old_tp:
                await session.execute(
                    update(Position)
                    .where(Position.id == p.id)
                    .values(take_profit_price=new_tp)
                )
                updated += 1
                print(f"  🔧 {ex.value} {p.symbol:18} TP: {old_tp:.6f} → {new_tp:.6f} (entry={ep:.6f}, +1.5%)")
            else:
                print(f"  ✅ {ex.value} {p.symbol:18} TP 已足够低: {old_tp:.6f} (skip)")
        await session.commit()
        print(f"\n共更新 {updated} 个持仓的止盈线到 1.5%")


asyncio.run(main())
