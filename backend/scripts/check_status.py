"""检查当前系统状态：交易员、持仓、盈亏"""
import asyncio
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, Position, PositionStatus
from sqlalchemy import select, text

async def main():
    async with AsyncSessionLocal() as s:
        # Check traders
        r = await s.execute(select(Trader).order_by(Trader.created_at.desc()))
        traders = r.scalars().all()
        print('=== TRADERS ===')
        for t in traders:
            cfg = t.config or {}
            print(f'  ID={t.id} name={t.name} exchange={t.exchange} type={t.trade_type} status={t.status}')
            print(f'    is_testnet={cfg.get("is_testnet",False)} capital={t.capital_usd} leverage={cfg.get("leverage")}')
            print(f'    symbols={cfg.get("symbols","ALL")[:40]}...')
        
        # Check open positions
        r2 = await s.execute(select(Position).where(Position.status == PositionStatus.open).order_by(Position.opened_at.desc()))
        pos = r2.scalars().all()
        print(f'\n=== OPEN POSITIONS ({len(pos)}) ===')
        for p in pos:
            print(f'  ID={p.id} exchange={p.exchange} symbol={p.symbol} side={p.side} amount={p.amount} entry={p.entry_price}')
            print(f'    unrealized_pnl={p.unrealized_pnl} trader_id={p.trader_id}')
        
        # Check today's closed PnL
        r3 = await s.execute(text(
            "SELECT exchange, SUM(realized_pnl) as total_pnl, COUNT(*) as cnt "
            "FROM positions WHERE status='closed' AND closed_at >= CURRENT_DATE GROUP BY exchange"
        ))
        closed = r3.all()
        print(f'\n=== TODAY CLOSED PNL ===')
        for c in closed:
            print(f'  exchange={c[0]} total_pnl={c[1]} trades={c[2]}')
        
        # Recent decision logs
        r4 = await s.execute(text(
            "SELECT trader_id, decision_json, timestamp "
            "FROM decision_logs ORDER BY timestamp DESC LIMIT 10"
        ))
        logs = r4.all()
        print(f'\n=== RECENT DECISIONS (last 10) ===')
        for l in logs:
            dj = l[1] or {}
            action = (dj.get("action") or dj.get("decision", {}).get("action") or "N/A") if isinstance(dj, dict) else "N/A"
            reason = (str(dj.get("reason", "") or dj.get("decision", {}).get("reason", "")))[:100] if isinstance(dj, dict) else "N/A"
            print(f'  trader={l[0]} action={action} reason={reason} time={l[2]}')

asyncio.run(main())