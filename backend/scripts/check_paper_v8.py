"""检查 v8 全币种模拟盘配置"""
import asyncio, json
import sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT name, status, trade_type, symbols, config->>'max_concurrent_positions' as max_pos "
            "FROM traders WHERE id IN "
            "('69c87d34-8c96-463f-bf9b-2a94c76c0882', '71c3edac-7340-4b93-adbb-2c4e1c416379')"
        ))
        for row in r.fetchall():
            print(f"{row[0]}: status={row[1]}, type={row[2]}, symbols={row[3]}, max_pos={row[4]}")

asyncio.run(main())