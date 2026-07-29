"""诊断实盘交易员的实际配置参数。"""
import asyncio
import json
from common.db import AsyncSessionLocal
from common.models import Trader, ApiKey
from sqlalchemy import select


async def main():
    async with AsyncSessionLocal() as s:
        q = (
            select(Trader, ApiKey.exchange, ApiKey.is_testnet)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Trader.status == "running")
        )
        rows = (await s.execute(q)).all()
        print(f"=== RUNNING REAL TRADERS ({len(rows)}) ===")
        for t, ex, is_test in rows:
            cfg = dict(t.config or {})
            print(f"\n  [{ex.value}] {t.name} (id={t.id})")
            print(f"    status={t.status}  symbols={getattr(t, 'symbols', 'N/A')}")
            print(f"    leverage={cfg.get('leverage', 'N/A')}")
            print(f"    position_size_pct={cfg.get('position_size_pct', 'N/A')}")
            print(f"    stop_loss_pct={cfg.get('stop_loss_pct', 'N/A')}")
            print(f"    take_profit_pct={cfg.get('take_profit_pct', 'N/A')}")
            print(f"    min_stop_loss_pct={cfg.get('min_stop_loss_pct', 'N/A')}")
            print(f"    micro_profit_threshold_pct={cfg.get('micro_profit_threshold_pct', 'N/A')}")
            print(f"    max_concurrent_positions_per_trader={cfg.get('max_concurrent_positions_per_trader', 'N/A')}")
            print(f"    exclude_non_crypto={cfg.get('exclude_non_crypto', 'N/A')}")


asyncio.run(main())
