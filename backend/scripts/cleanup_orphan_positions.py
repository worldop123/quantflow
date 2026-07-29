"""清理孤儿持仓(无有效 trader 的 RESOLV/CHZ/SPACE 虚假暴利记录)。

这些持仓 trader_id 为 NULL 或指向已删除 trader,realized_pnl 虚高(+1726 USDT),
严重失真实盘 P&L 监控。将其 realized_pnl/unrealized_pnl 置 0 并标记 protection_mode。
"""
import asyncio
from sqlalchemy import select, update
from common.db import AsyncSessionLocal
from common.models import Position as P, PositionStatus, Trader


async def main():
    async with AsyncSessionLocal() as s:
        # 找所有 trader_id 为 NULL 或指向不存在 trader 的持仓
        r = await s.execute(
            select(P).outerjoin(Trader, P.trader_id == Trader.id)
            .where(
                P.status == PositionStatus.closed,
                Trader.id.is_(None),  # trader 不存在
            )
        )
        orphans = r.scalars().all()
        print(f"=== 找到 {len(orphans)} 个孤儿持仓(trader 不存在) ===")
        total_pnl = 0.0
        for p in orphans:
            pnl = float(p.realized_pnl or 0)
            total_pnl += pnl
            print(f"  {p.exchange.value} {p.symbol:<20} pnl={pnl:+10.4f} trader_id={p.trader_id}")

        if not orphans:
            print("无孤儿持仓需清理")
            return

        print(f"\n孤儿持仓总 realized_pnl = {total_pnl:+.4f} (虚假利润,需清零)")

        # 清零 realized_pnl 和 unrealized_pnl,标记为孤儿
        for p in orphans:
            p.realized_pnl = 0.0
            p.unrealized_pnl = 0.0
            p.protection_mode = "orphan_cleaned"

        await s.commit()
        print(f"已清零 {len(orphans)} 个孤儿持仓的 P&L,标记 protection_mode=orphan_cleaned")


asyncio.run(main())
