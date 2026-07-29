"""模拟盘实时监控 - 每30秒刷新"""
import asyncio
import sys
from pathlib import Path
from datetime import datetime, timezone
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def snapshot():
    async with AsyncSessionLocal() as s:
        # 今日盈亏
        r = await s.execute(text(
            "SELECT p.exchange, SUM(p.realized_pnl) as total_pnl, COUNT(*) as cnt "
            "FROM positions p "
            "WHERE p.status = 'closed' AND p.closed_at >= CURRENT_DATE "
            "GROUP BY p.exchange"
        ))
        closed = {row[0]: (float(row[1] or 0), row[2]) for row in r.all()}
        
        # 持仓
        r2 = await s.execute(text(
            "SELECT p.exchange, p.symbol, p.side, p.amount, p.entry_price, "
            "p.current_price, p.unrealized_pnl, t.name as trader_name "
            "FROM positions p LEFT JOIN traders t ON p.trader_id = t.id "
            "WHERE p.status = 'open' "
            "ORDER BY p.exchange, p.unrealized_pnl DESC"
        ))
        positions = r2.all()
        
        # 最近决策
        r3 = await s.execute(text(
            "SELECT t.name, d.decision_json->>'action' as action, "
            "d.decision_json->>'side' as side, "
            "d.decision_json->>'symbol' as symbol, "
            "d.decision_json->>'reason' as reason, "
            "d.timestamp "
            "FROM decision_logs d LEFT JOIN traders t ON d.trader_id = t.id "
            "WHERE d.timestamp >= NOW() - INTERVAL '3 minutes' "
            "ORDER BY d.timestamp DESC LIMIT 10"
        ))
        decisions = r3.all()
        
        now = datetime.now(timezone.utc).strftime('%H:%M:%S')
        print(f"\n{'='*60}")
        print(f"  📊 模拟盘监控 [{now}]")
        print(f"{'='*60}")
        
        # 盈亏汇总
        total_pnl = sum(v[0] for v in closed.values())
        total_trades = sum(v[1] for v in closed.values())
        print(f"\n  💰 今日已平仓盈亏:")
        for ex in ['binance', 'okx']:
            pnl, cnt = closed.get(ex, (0, 0))
            emoji = "🟢" if pnl > 0 else "🔴" if pnl < 0 else "⚪"
            print(f"     {emoji} {ex}: {pnl:+.4f} USDT ({cnt}笔)")
        emoji_total = "🟢" if total_pnl > 0 else "🔴" if total_pnl < 0 else "⚪"
        print(f"     {emoji_total} 合计: {total_pnl:+.4f} USDT ({total_trades}笔)")
        print(f"     🎯 目标: 2000 USDT | 进度: {max(0, total_pnl)/2000*100:.1f}%")
        
        # 持仓
        print(f"\n  📈 当前持仓 ({len(positions)}个):")
        if positions:
            for p in positions:
                pnl = float(p[6] or 0)
                emoji = "🟢" if pnl > 0 else "🔴" if pnl < 0 else "⚪"
                print(f"     {emoji} [{p[0]}] {p[1]} {p[2]} {p[3]} @{p[4]}→{p[5]} uPnL={pnl:+.4f} ({p[7] or 'ghost'})")
        else:
            print(f"     (无持仓)")
        
        # 最近决策
        print(f"\n  🧠 最近决策:")
        if decisions:
            for d in decisions[:8]:
                action_emoji = {"buy": "🟩", "sell": "🟥", "hold": "⏸️"}.get(d[1], "❓")
                print(f"     {action_emoji} [{d[0]}] {d[1]}/{d[2]} {d[3]}: {d[4][:60] if d[4] else 'N/A'}")
        else:
            print(f"     (近3分钟无决策)")

async def main():
    while True:
        try:
            await snapshot()
        except Exception as e:
            print(f"监控异常: {e}")
        await asyncio.sleep(30)

if __name__ == "__main__":
    asyncio.run(main())