"""模拟盘实时监控: 交易决策、持仓、盈亏"""
import asyncio, sys, json
from pathlib import Path
from datetime import datetime, timezone, timedelta
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from common.models import DecisionLog, Position, PositionStatus, Trader
from sqlalchemy import select, desc, func

async def check():
    async with AsyncSessionLocal() as s:
        now = datetime.now(tz=timezone.utc)
        since = now - timedelta(minutes=5)
        
        # 1) 最近决策
        r = await s.execute(
            select(DecisionLog).where(
                DecisionLog.timestamp >= since
            ).order_by(desc(DecisionLog.timestamp)).limit(15)
        )
        logs = r.scalars().all()
        
        print(f"\n{'='*70}")
        print(f"📊 模拟盘监控 {now.strftime('%H:%M:%S')}")
        print(f"{'='*70}")
        
        # 2) 按交易员统计
        traders = {}
        for l in logs:
            dj = l.decision_json or {}
            tid = str(l.trader_id)
            if tid not in traders:
                traders[tid] = {"name": "?", "decisions": 0, "actions": []}
            traders[tid]["decisions"] += 1
            traders[tid]["actions"].append(dj.get("action", "?"))
            traders[tid]["name"] = dj.get("trader_name", "?")
        
        for tid, info in traders.items():
            buys = info["actions"].count("buy")
            sells = info["actions"].count("sell")
            holds = info["actions"].count("hold")
            print(f"\n  🧑 {info['name']} ({tid[:8]}): {info['decisions']}次决策 "
                  f"| buy={buys} sell={sells} hold={holds}")
        
        # 3) 最近决策详情
        if logs:
            print(f"\n  📋 最近决策:")
            for l in logs[:8]:
                dj = l.decision_json or {}
                tid = str(l.trader_id)[:8]
                sym = dj.get("symbol", "?")
                act = dj.get("action", "?")
                side = dj.get("side", "?")
                conf = dj.get("confidence", 0)
                reason = (dj.get("reason", "") or "")[:60]
                # 提取执行状态
                order_status = dj.get("order_status", "?")
                is_testnet = dj.get("is_testnet", False)
                tag = "📝" if is_testnet else "💰"
                print(f"  {tag} {l.timestamp.strftime('%H:%M:%S')} | {sym} | {act}/{side} "
                      f"| conf={conf:.2f} | status={order_status} | {reason}")
        
        # 4) 持仓
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        positions = r.scalars().all()
        print(f"\n  📦 当前持仓: {len(positions)}个")
        total_pnl = 0.0
        for p in positions:
            tn = p.trader.name if p.trader else "?"
            pnl = float(p.unrealized_pnl or 0)
            total_pnl += pnl
            print(f"    {p.symbol} | {p.side} | amt={p.amount} | "
                  f"entry={p.entry_price} | mark={p.mark_price} | "
                  f"pnl={pnl:+.4f} | {tn}")
        
        if total_pnl != 0:
            print(f"    总未实现盈亏: {total_pnl:+.4f} USDT")
        
        if not logs and not positions:
            print(f"\n  ⏳ 等待首次决策... (交易员刚启动,决策间隔60s)")

async def main():
    print("🔍 模拟盘监控启动 (每30秒刷新, Ctrl+C 退出)")
    for i in range(20):  # 监控10分钟
        try:
            await check()
        except Exception as e:
            print(f"\n  ⚠️ 检查异常: {e}")
        await asyncio.sleep(30)

asyncio.run(main())