"""检查所有交易员和持仓状态"""
import asyncio, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        print("=== 所有运行中交易员 ===")
        r = await s.execute(text(
            "SELECT id, name, exchange, trade_type, config->>'is_testnet' as testnet, "
            "status, capital_usd FROM traders WHERE status='running' "
            "ORDER BY config->>'is_testnet', exchange"
        ))
        for row in r.fetchall():
            print(f"  {row[1]:30s} exch={row[2]:8s} type={row[3]:8s} "
                  f"testnet={row[4]:5s} cap={row[5]} status={row[6]}")

        print("\n=== 所有开仓持仓 ===")
        r2 = await s.execute(text(
            "SELECT id, trader_id, symbol, side, amount, status FROM positions "
            "WHERE status='open' ORDER BY symbol"
        ))
        rows = r2.fetchall()
        if rows:
            for row in rows:
                print(f"  trader={str(row[1])[:12]}... sym={row[2]:20s} "
                      f"side={row[3]:5s} amt={row[4]}")
        else:
            print("  (无持仓)")

asyncio.run(main())