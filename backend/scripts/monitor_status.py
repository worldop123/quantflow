"""监控模拟盘交易状态"""
import asyncio, sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from sqlalchemy import text
from datetime import datetime, timezone, timedelta

async def monitor():
    async with AsyncSessionLocal() as s:
        # 1. 交易员状态
        print("=== 交易员 ===")
        r = await s.execute(text(
            "SELECT id, name, exchange, trade_type, status, capital_usd, config FROM traders ORDER BY name"
        ))
        for row in r:
            tid, name, exch, ttype, status, capital, config = row
            is_testnet = config.get("is_testnet", False) if isinstance(config, dict) else False
            print(f"  {name:25s} | {exch:10s} | {ttype:10s} | {status:10s} | testnet={is_testnet} | capital={capital}")

        # 2. 开仓持仓
        r = await s.execute(text(
            "SELECT exchange, symbol, side, amount, entry_price, unrealized_pnl, opened_at FROM positions WHERE status = 'open' ORDER BY exchange"
        ))
        positions = r.all()
        print(f"\n=== 开仓持仓 ({len(positions)}个) ===")
        for p in positions:
            print(f"  {p[0]:10s} | {str(p[1]):20s} | {str(p[2]):6s} | amt={p[3]} | entry={p[4]} | pnl={p[5]} | opened={p[6]}")

        # 3. 最近决策
        r = await s.execute(text(
            "SELECT dl.trader_id, t.name, dl.timestamp, dl.decision_json, dl.latency_ms "
            "FROM decision_logs dl LEFT JOIN traders t ON dl.trader_id = t.id "
            "ORDER BY dl.timestamp DESC LIMIT 10"
        ))
        decisions = r.all()
        print(f"\n=== 最近决策 ({len(decisions)}条) ===")
        for d in decisions:
            dj = d[3]
            action = ""
            if isinstance(dj, dict):
                action = dj.get("action", "?")
                conf = dj.get("confidence", "?")
                reason = str(dj.get("reason", ""))[:80]
            elif isinstance(dj, str):
                try:
                    dj2 = json.loads(dj)
                    action = dj2.get("action", "?")
                    conf = dj2.get("confidence", "?")
                    reason = str(dj2.get("reason", ""))[:80]
                except:
                    action = "parse_err"
                    reason = ""
            print(f"  [{d[2]}] {d[1]:25s} | action={action:6s} | conf={conf} | {reason} | latency={d[4]}ms")

        # 4. 今日已平仓盈亏
        r = await s.execute(text(
            "SELECT exchange, SUM(realized_pnl) as total_pnl, COUNT(*) as cnt FROM positions "
            "WHERE status = 'closed' AND closed_at >= CURRENT_DATE GROUP BY exchange"
        ))
        print("\n=== 今日已平仓盈亏 ===")
        for row in r:
            print(f"  {row[0]:10s} | total_pnl={row[1]} | trades={row[2]}")

        # 5. 最近订单
        r = await s.execute(text(
            "SELECT exchange, symbol, side, order_type, amount, price, status, created_at "
            "FROM orders ORDER BY created_at DESC LIMIT 10"
        ))
        orders = r.all()
        print(f"\n=== 最近订单 ({len(orders)}条) ===")
        for o in orders:
            print(f"  [{o[7]}] {o[0]:10s} | {str(o[1]):20s} | {str(o[2]):6s} | {str(o[3]):10s} | amt={o[4]} | price={o[5]} | {o[6]}")


asyncio.run(monitor())