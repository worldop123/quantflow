"""启动Binance模拟盘现货交易员并查看最新日志"""
import asyncio
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        await s.execute(text(
            "UPDATE traders SET status='running' WHERE id='69c87d34-8c96-463f-bf9b-2a94c76c0882'"
        ))
        await s.commit()
        print('Binance 模拟盘合约(现货) 已启动')
        
        r = await s.execute(text(
            "SELECT trader_id, decision_json, timestamp FROM decision_logs ORDER BY timestamp DESC LIMIT 5"
        ))
        for row in r:
            dj = row[1] or {}
            if isinstance(dj, dict):
                action = dj.get('action', 'N/A')
                symbol = dj.get('symbol', 'N/A')
                reason = str(dj.get('reason', '')[:120])
            else:
                action = 'N/A'
                symbol = 'N/A'
                reason = 'N/A'
            print(f'{row[2]} trader={str(row[0])[:8]}... symbol={symbol} action={action} reason={reason}')

asyncio.run(main())