"""快速快照"""
import asyncio, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT p.exchange, SUM(p.realized_pnl), COUNT(*) "
            "FROM positions p WHERE p.status='closed' AND p.closed_at >= CURRENT_DATE "
            "GROUP BY p.exchange"
        ))
        closed = {row[0]: (float(row[1] or 0), row[2]) for row in r.all()}
        total = sum(v[0] for v in closed.values())
        trades = sum(v[1] for v in closed.values())
        print(f"OKX: {closed.get('okx', (0,0))[0]:+.4f} USDT ({closed.get('okx', (0,0))[1]}笔)")
        print(f"Binance: {closed.get('binance', (0,0))[0]:+.4f} USDT ({closed.get('binance', (0,0))[1]}笔)")
        print(f"合计: {total:+.4f} USDT ({trades}笔)")
        print(f"目标2000 USDT进度: {max(0,total)/2000*100:.1f}%")

        r2 = await s.execute(text(
            "SELECT p.symbol, p.side, p.unrealized_pnl, t.name "
            "FROM positions p LEFT JOIN traders t ON p.trader_id=t.id "
            "WHERE p.status='open' ORDER BY p.unrealized_pnl DESC"
        ))
        positions = r2.all()
        print(f"\n持仓({len(positions)}个):")
        for p in positions:
            print(f"  {p[0]} {p[1]} uPnL={float(p[2]):+.4f} ({p[3]})")

        r3 = await s.execute(text(
            "SELECT t.name, d.decision_json->>'action', d.decision_json->>'symbol', "
            "d.decision_json->>'reason', d.timestamp "
            "FROM decision_logs d LEFT JOIN traders t ON d.trader_id=t.id "
            "WHERE d.timestamp >= NOW() - INTERVAL '3 minutes' "
            "ORDER BY d.timestamp DESC LIMIT 8"
        ))
        decisions = r3.all()
        print(f"\n最近决策:")
        for d in decisions:
            print(f"  [{d[0]}] {d[1]} {d[2]}: {(d[3] or '')[:80]}")

asyncio.run(main())