"""检查模拟盘交易员配置详情"""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select
import json

async def main():
    async with AsyncSessionLocal() as session:
        demo_ids = [
            "69c87d34-8c96-463f-bf9b-2a94c76c0882",  # Binance Futures Demo
            "71c3edac-7340-4b93-adbb-2c4e1c416379",  # OKX Futures Demo
        ]
        for tid in demo_ids:
            result = await session.execute(select(Trader).where(Trader.id == tid))
            t = result.scalars().first()
            if t:
                print(f"\n=== {t.name} ({t.id}) ===")
                print(f"  exchange: {t.exchange}")
                print(f"  trade_type: {t.trade_type}")
                print(f"  status: {t.status}")
                print(f"  capital_usd: {t.capital_usd}")
                print(f"  strategy_plugin: {t.strategy_plugin}")
                print(f"  risk_level: {t.risk_level}")
                print(f"  symbols count: {len(t.symbols) if t.symbols else 0}")
                if t.symbols and len(t.symbols) <= 20:
                    print(f"  symbols: {t.symbols}")
                elif t.symbols:
                    print(f"  symbols (first 5): {t.symbols[:5]}")
                    print(f"  symbols (last 5): {t.symbols[-5:]}")
                print(f"  config: {json.dumps(t.config, indent=4, default=str) if t.config else 'None'}")
                print(f"  decision_model: {t.decision_model}")
                print(f"  llm_model: {t.llm_model}")
            else:
                print(f"\n=== Trader {tid} NOT FOUND ===")

asyncio.run(main())