"""检查 Instrument 表 OKX 合约交易对"""
import asyncio
import sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        checks = [
            ("OKX swap testnet=false", "okx", "swap", False),
            ("OKX swap testnet=true", "okx", "swap", True),
            ("Binance swap testnet=false", "binance", "swap", False),
            ("Binance swap testnet=true", "binance", "swap", True),
        ]
        for label, ex, mt, tn in checks:
            r = await s.execute(text(
                f"SELECT COUNT(*) FROM instruments WHERE exchange='{ex}' AND market_type='{mt}' AND is_active=true AND is_testnet={tn}"
            ))
            count = r.fetchone()[0]
            print(f"{label}: {count}")

        # Sample OKX testnet symbols
        r = await s.execute(text(
            "SELECT symbol FROM instruments WHERE exchange='okx' AND market_type='swap' AND is_active=true AND is_testnet=true LIMIT 10"
        ))
        print(f"\nOKX testnet swap samples:")
        for row in r.fetchall():
            print(f"  {row[0]}")

asyncio.run(main())