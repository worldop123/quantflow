"""检查模拟盘运行状态和盈亏"""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        # 模拟盘交易员
        r = await s.execute(text(
            "SELECT id, name, exchange, trade_type, status, capital_usd, "
            "config->>'is_testnet' as is_testnet, "
            "config->>'leverage' as leverage, "
            "config->>'timeframe' as timeframe "
            "FROM traders WHERE config->>'is_testnet' = 'true' "
            "AND status = 'running'"
        ))
        traders = r.all()
        print("=== 模拟盘交易员 ===")
        for t in traders:
            print(f"  {t[1]} ({t[2]}): status={t[4]} capital={t[5]} leverage={t[7]} timeframe={t[8]}")

        # 持仓按交易员
        r2 = await s.execute(text(
            "SELECT p.exchange, p.symbol, p.side, p.amount, p.entry_price, "
            "p.current_price, p.unrealized_pnl, p.realized_pnl, p.status, "
            "t.name as trader_name, p.opened_at "
            "FROM positions p LEFT JOIN traders t ON p.trader_id = t.id "
            "WHERE p.status = 'open' "
            "ORDER BY p.exchange, p.symbol"
        ))
        positions = r2.all()
        print("\n=== 当前持仓 ===")
        if positions:
            for p in positions:
                print(f"  [{p[0]}] {p[1]} {p[2]} {p[3]} @{p[4]}→{p[5]} uPnL={p[6]} rPnL={p[7]} trader={p[9]} opened={p[10]}")
        else:
            print("  (无)")

        # 今日已平仓盈亏
        r3 = await s.execute(text(
            "SELECT p.exchange, SUM(p.realized_pnl) as total_pnl, COUNT(*) as cnt "
            "FROM positions p "
            "WHERE p.status = 'closed' AND p.closed_at >= CURRENT_DATE "
            "GROUP BY p.exchange"
        ))
        closed = r3.all()
        print("\n=== 今日已平仓盈亏 ===")
        if closed:
            for c in closed:
                print(f"  [{c[0]}] 总盈亏={c[1]} 平仓数={c[2]}")
        else:
            print("  (今日无平仓)")

        # 最近决策
        r4 = await s.execute(text(
            "SELECT d.trader_id, t.name, d.decision_json->>'action' as action, "
            "d.decision_json->>'side' as side, "
            "d.decision_json->>'confidence' as confidence, "
            "d.decision_json->>'symbol' as symbol, "
            "d.timestamp "
            "FROM decision_logs d LEFT JOIN traders t ON d.trader_id = t.id "
            "ORDER BY d.timestamp DESC LIMIT 15"
        ))
        decisions = r4.all()
        print("\n=== 最近15条决策 ===")
        for d in decisions:
            print(f"  [{d[6]}] {d[1]} action={d[2]} side={d[3]} conf={d[4]} symbol={d[5]}")

asyncio.run(main())