"""快速检查最近决策"""
import asyncio, sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from common.models import DecisionLog
from sqlalchemy import select, desc

async def main():
    async with AsyncSessionLocal() as s:
        since = datetime.now(tz=timezone.utc) - timedelta(minutes=15)
        r = await s.execute(
            select(DecisionLog).where(
                DecisionLog.timestamp >= since
            ).order_by(desc(DecisionLog.timestamp)).limit(20)
        )
        for l in r.scalars().all():
            dj = l.decision_json or {}
            tid = str(l.trader_id)[:8]
            sym = dj.get("symbol", "?")
            act = dj.get("action", "?")
            side = dj.get("side", "?")
            conf = dj.get("confidence", 0)
            reason = (dj.get("reason", "") or "")[:80]
            print(f'{l.timestamp.strftime("%H:%M:%S")} | {tid} | {sym} | {act}/{side} | conf={conf:.2f} | {reason}')

asyncio.run(main())