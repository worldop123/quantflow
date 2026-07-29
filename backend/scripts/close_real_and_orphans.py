"""关闭实盘持仓 + 清理孤儿持仓 + 停止实盘交易员"""
import asyncio, sys
from datetime import datetime, timezone
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader, TraderStatus
from sqlalchemy import select

async def main():
    async with AsyncSessionLocal() as s:
        # 1. Find all open positions
        r = await s.execute(select(Position).where(Position.status == PositionStatus.open))
        positions = r.scalars().all()
        print(f'=== 共 {len(positions)} 个持仓 ===')

        orphan_count = 0
        real_count = 0

        for p in positions:
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            t = rt.scalar_one_or_none()

            if t is None:
                print(f'  [ORPHAN] 清理: {p.symbol} {p.side} amt={p.amount}')
                p.status = PositionStatus.closed
                p.closed_at = datetime.now(tz=timezone.utc)
                orphan_count += 1
            else:
                cfg = t.config or {}
                is_testnet = cfg.get('is_testnet', True)
                if not is_testnet:
                    print(f'  [REAL] 需要平仓: {p.symbol} {p.side} amt={p.amount} trader={t.name}')
                    real_count += 1

        await s.commit()
        print(f'\n清理孤儿持仓: {orphan_count} 个')
        print(f'实盘持仓需平仓: {real_count} 个')

        # 2. Stop real traders
        r = await s.execute(
            select(Trader).where(
                Trader.status == TraderStatus.running,
                Trader.trade_type == 'futures'
            )
        )
        traders = r.scalars().all()
        stopped = 0
        for t in traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', True)
            if not is_testnet:
                print(f'  停止实盘交易员: {t.name} (was {t.status.value})')
                t.status = TraderStatus.stopped
                stopped += 1

        await s.commit()
        print(f'停止实盘交易员: {stopped} 个')

asyncio.run(main())