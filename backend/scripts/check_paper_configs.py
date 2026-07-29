"""Check paper trader configs from DB."""
import asyncio
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        # Check trader columns
        r0 = await s.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name='traders'"
        ))
        print("=== Trader Columns ===")
        for row in r0:
            print(f"  {row[0]}")
        
        r = await s.execute(text(
            "SELECT id, name, config, status, risk_level FROM traders WHERE name LIKE '%模拟%'"
        ))
        print("\n=== Paper Traders ===")
        for row in r:
            print(f"Trader: {row[1]}")
            print(f"  ID: {row[0]}")
            print(f"  Status: {row[3]}")
            print(f"  RiskLevel: {row[4]}")
            print(f"  Config: {row[2]}")
            print()
        
        # Check risk configs table
        r2 = await s.execute(text(
            "SELECT table_name FROM information_schema.tables WHERE table_name LIKE '%risk%'"
        ))
        print("=== Risk Tables ===")
        for row in r2:
            print(f"  {row[0]}")

asyncio.run(main())