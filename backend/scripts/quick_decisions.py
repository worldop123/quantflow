"""Quick check recent decisions"""
import asyncio
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT trader_id, decision_json, timestamp FROM decision_logs ORDER BY timestamp DESC LIMIT 5"
        ))
        for row in r.all():
            dj = row[1] or {}
            action = "N/A"
            if isinstance(dj, dict):
                action = dj.get("action") or dj.get("decision", {}).get("action", "N/A")
            reason = ""
            if isinstance(dj, dict):
                reason = str(dj.get("reason", "") or dj.get("decision", {}).get("reason", ""))[:80]
            print(f"time={row[2]} trader={str(row[0])[:8]}... action={action} reason={reason}")

asyncio.run(main())