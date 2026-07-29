"""模拟盘 v5 实时监控：追踪两个交易所模拟盘合约盈亏

目标: 2000 USDT/天稳定盈利
"""
import asyncio, sys, json
from pathlib import Path
from datetime import datetime, timezone
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from sqlalchemy import text

DEMO_IDS = {
    "69c87d34-8c96-463f-bf9b-2a94c76c0882": "Binance",
    "71c3edac-7340-4b93-adbb-2c4e1c416379": "OKX",
}


async def monitor():
    async with AsyncSessionLocal() as session:
        # 1. 开仓持仓
        result = await session.execute(text(
            "SELECT exchange, symbol, side, amount, entry_price, unrealized_pnl, "
            "opened_at, trader_id "
            "FROM positions WHERE status = 'open' ORDER BY unrealized_pnl DESC"
        ))
        positions = result.all()

        # 2. 最近决策
        result2 = await session.execute(text(
            "SELECT trader_id, decision_json, timestamp "
            "FROM decision_logs ORDER BY timestamp DESC LIMIT 10"
        ))
        decisions = result2.all()

        # 3. 已平仓总盈亏(今天)
        result3 = await session.execute(text(
            "SELECT exchange, SUM(realized_pnl) as total_pnl, COUNT(*) as cnt "
            "FROM positions WHERE status = 'closed' "
            "AND closed_at >= CURRENT_DATE "
            "GROUP BY exchange"
        ))
        closed_pnl = result3.all()

        print("=" * 70)
        print(f"📊 模拟盘合约监控 - {datetime.now(tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
        print("=" * 70)

        # 持仓
        print("\n📌 当前持仓:")
        if positions:
            total_unrealized = 0
            for p in positions:
                tid = str(p[7])[:8] if p[7] else "?"
                name = DEMO_IDS.get(str(p[7]), tid)
                total_unrealized += float(p[5] or 0)
                print(f"  [{name}] {p[0]} {p[1]} {p[2]} {p[3]} @{p[4]} PnL={p[5]}")
            print(f"  📈 总未实现盈亏: {total_unrealized:.4f} USDT")
        else:
            print("  (无开仓持仓)")

        # 已平仓盈亏
        print("\n💰 今日已实现盈亏:")
        if closed_pnl:
            total_closed = 0
            for c in closed_pnl:
                total_closed += float(c[1] or 0)
                print(f"  {c[0]}: {c[1]:.4f} USDT ({c[2]} 笔)")
            print(f"  📈 今日总已实现: {total_closed:.4f} USDT")
        else:
            print("  (今日无平仓)")

        # 最近决策
        print("\n🧠 最近 AI 决策:")
        for d in decisions:
            tid = str(d[0])[:8] if d[0] else "?"
            name = DEMO_IDS.get(str(d[0]), tid)
            dj = d[1] or {}
            action = dj.get("action", "?")
            symbol = dj.get("symbol", "?")
            amount = dj.get("amount", 0)
            conf = dj.get("confidence", 0)
            reason = str(dj.get("reason", ""))[:80]
            status = "✅" if "失败" not in reason and "跳过" not in reason and "否决" not in reason else "❌"
            print(f"  {status} [{name}] {d[2]} {action} {symbol} x{amount} conf={conf}")
            if "失败" in reason or "跳过" in reason or "否决" in reason:
                print(f"     ↳ {reason}")

        print()

asyncio.run(monitor())