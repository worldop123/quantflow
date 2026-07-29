"""检查系统状态 v5"""
import asyncio, sys, os
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, Position, PositionStatus, ApiKey
from sqlalchemy import select, func

async def main():
    async with AsyncSessionLocal() as s:
        # Trader status
        r = await s.execute(
            select(Trader.status, func.count().label('cnt'))
            .group_by(Trader.status)
        )
        print('=== Trader Status ===')
        for row in r.all():
            print(f'  {row[0].value}: {row[1]}')
        
        # Open positions
        r2 = await s.execute(
            select(Position.status, Position.exchange, func.count().label('cnt'))
            .where(Position.status == PositionStatus.open)
            .group_by(Position.status, Position.exchange)
        )
        print('')
        print('=== Open Positions by Exchange ===')
        for row in r2.all():
            print(f'  {row[1].value}: {row[2]}')
        
        total = (await s.execute(
            select(func.count()).select_from(Position)
            .where(Position.status == PositionStatus.open)
        )).scalar()
        print(f'')
        print(f'Total open positions: {total}')
        
        # Running traders with config
        r4 = await s.execute(
            select(Trader.name, Trader.status, Trader.exchange, Trader.trade_type, Trader.config, Trader.id)
            .where(Trader.status.in_([TraderStatus.running, TraderStatus.starting]))
        )
        rows = r4.all()
        print(f'')
        print(f'=== Running/Starting Traders ({len(rows)}) ===')
        for row in rows:
            cfg = row[4] or {}
            is_testnet = cfg.get('is_testnet', '?')
            ex = row[2].value if row[2] else 'N/A'
            tt = row[3].value if row[3] else 'N/A'
            print(f'  {row[0]} | {row[1].value} | {ex} | {tt} | testnet={is_testnet}')
        
        # All traders
        r5 = await s.execute(
            select(Trader.name, Trader.status, Trader.exchange, Trader.trade_type, Trader.config, Trader.id)
        )
        all_rows = r5.all()
        print(f'')
        print(f'=== All Traders ({len(all_rows)}) ===')
        for row in all_rows:
            cfg = row[4] or {}
            is_testnet = cfg.get('is_testnet', '?')
            ex = row[2].value if row[2] else 'N/A'
            tt = row[3].value if row[3] else 'N/A'
            print(f'  [{row[1].value}] {row[0]} | {ex} | {tt} | testnet={is_testnet}')

        # Open position details
        r6 = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id, isouter=True)
            .where(Position.status == PositionStatus.open)
        )
        pos_rows = r6.all()
        print(f'')
        print(f'=== Open Position Details ({len(pos_rows)}) ===')
        for pos, trader in pos_rows:
            tname = trader.name if trader else 'N/A (orphan)'
            tstatus = trader.status.value if trader and trader.status else 'N/A'
            cfg = trader.config if trader else {}
            is_testnet = cfg.get('is_testnet', '?')
            print(f'  [{pos.exchange.value}] {pos.symbol} side={pos.side} amt={pos.amount} '
                  f'entry={pos.entry_price} sl={pos.stop_loss_price} tp={pos.take_profit_price} '
                  f'pnl={pos.unrealized_pnl} trader={tname} testnet={is_testnet}')

        # API keys
        r7 = await s.execute(select(ApiKey))
        keys = r7.scalars().all()
        print(f'')
        print(f'=== API Keys ({len(keys)}) ===')
        for k in keys:
            print(f'  tenant={str(k.tenant_id)[:8]} exchange={k.exchange.value} testnet={k.is_testnet} label={k.label}')

asyncio.run(main())