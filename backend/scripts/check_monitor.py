"""检查本地止损监控条目和DB持仓状态"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader
from risk.local_stop_monitor import LocalStopMonitor
from sqlalchemy import select

async def main():
    # Check DB positions
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id, isouter=True)
            .where(Position.status == PositionStatus.open)
        )
        rows = r.all()
        print(f'=== DB Open Positions ({len(rows)}) ===')
        for pos, trader in rows:
            tname = trader.name if trader else 'N/A'
            print(f'  [{pos.exchange.value}] {pos.symbol} side={pos.side} amt={pos.amount} '
                  f'entry={pos.entry_price} sl={pos.stop_loss_price} tp={pos.take_profit_price} '
                  f'pnl={pos.unrealized_pnl} trader={tname} mode={pos.protection_mode}')
    
    # Check local stop monitor entries
    monitor = LocalStopMonitor.get_instance()
    entries = await monitor.list_entries()
    print(f'')
    print(f'=== LocalStopMonitor Entries ({len(entries)}) ===')
    for e in entries:
        print(f'  [{e.exchange_id}] {e.symbol} side={e.side} amt={e.amount} '
              f'sl={e.stop_loss} tp={e.take_profit} entry={e.entry_price} '
              f'triggered={e.triggered} attempts={e.close_attempts}')

asyncio.run(main())