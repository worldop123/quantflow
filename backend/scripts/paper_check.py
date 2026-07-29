"""全面检查模拟盘状态"""
import asyncio, sys, json
from pathlib import Path
from datetime import datetime, timezone, timedelta
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from common.models import Trader, DecisionLog, Position, PositionStatus, ApiKey
from sqlalchemy import select, desc, func

async def main():
    async with AsyncSessionLocal() as s:
        now = datetime.now(tz=timezone.utc)
        
        # 1) 模拟盘交易员
        print("=" * 60)
        print("📊 模拟盘交易员详情:")
        r = await s.execute(
            select(Trader).where(Trader.config.contains({"is_testnet": True}))
        )
        for t in r.scalars().all():
            cfg = t.config or {}
            print(f"\n  [{t.name}] id={t.id}")
            print(f"    status={t.status.value} | exchange={t.exchange} | trade_type={t.trade_type.value}")
            print(f"    capital={t.capital_usd} | leverage={cfg.get('leverage', '?')} | timeframe={cfg.get('timeframe', '?')}")
            print(f"    allow_short={cfg.get('allow_short')} | skip_risk={cfg.get('skip_risk_review')} | enabled_roles={cfg.get('enabled_roles')}")
            print(f"    strategy={t.strategy_plugin} | symbols={t.symbols[:3]}...({len(t.symbols)} total)")

        # 2) 最近决策日志
        print("\n" + "=" * 60)
        print("📋 最近30条决策日志:")
        r = await s.execute(
            select(DecisionLog).order_by(desc(DecisionLog.timestamp)).limit(30)
        )
        logs = r.scalars().all()
        if not logs:
            print("  (无决策日志！)")
        for l in logs:
            dj = l.decision_json or {}
            action = dj.get('action', '?')
            symbol = dj.get('symbol', '?')
            side = dj.get('side', '?')
            reason = (dj.get('reason', '') or '')[:80]
            conf = dj.get('confidence', 0)
            executed = dj.get('executed', '?')
            print(f"  {l.timestamp.strftime('%m-%d %H:%M:%S')} | {symbol} | {action}/{side} | conf={conf:.2f} | exec={executed} | {reason}")

        # 3) 持仓
        print("\n" + "=" * 60)
        print("📦 当前持仓:")
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        positions = r.scalars().all()
        if not positions:
            print("  (无持仓)")
        for p in positions:
            tn = p.trader.name if p.trader else '?'
            print(f"  {p.symbol} | {p.side} | amt={p.amount} | entry={p.entry_price} | pnl={p.unrealized_pnl} | trader={tn}")

        # 4) 统计最近1小时
        since = now - timedelta(hours=1)
        r = await s.execute(
            select(func.count(DecisionLog.id)).where(DecisionLog.timestamp >= since)
        )
        count_1h = r.scalar() or 0
        print(f"\n📈 最近1小时决策数: {count_1h}")
        
        r = await s.execute(
            select(DecisionLog).where(DecisionLog.timestamp >= since).order_by(desc(DecisionLog.timestamp)).limit(10)
        )
        for l in r.scalars().all():
            dj = l.decision_json or {}
            print(f"  {l.timestamp.strftime('%H:%M:%S')} | {dj.get('symbol','?')} | {dj.get('action','?')}/{dj.get('side','?')} | {dj.get('reason','')[:60]}")

        # 5) 测试网 API Key
        print("\n" + "=" * 60)
        print("🔑 测试网 API Key:")
        r = await s.execute(
            select(ApiKey).where(ApiKey.is_testnet == True)
        )
        for k in r.scalars().all():
            print(f"  {k.exchange} | label={k.label} | api_key={k.api_key[:10]}...")

asyncio.run(main())