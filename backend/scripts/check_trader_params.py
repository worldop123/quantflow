"""查看实盘交易员的风险参数配置。"""
from __future__ import annotations

import asyncio

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Trader


async def main() -> None:
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Trader, ApiKey)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False))
        )
        for trader, _key in result.all():
            cfg = trader.config or {}
            print(f"=== {trader.exchange.value} {trader.name} (status={trader.status}) ===")
            print(f"  position_size_pct: {cfg.get('position_size_pct')}")
            print(f"  max_concurrent_positions_per_trader: {cfg.get('max_concurrent_positions_per_trader')}")
            print(f"  stop_loss_pct: {cfg.get('stop_loss_pct')}")
            print(f"  take_profit_pct: {cfg.get('take_profit_pct')}")
            print(f"  micro_profit_threshold_pct: {cfg.get('micro_profit_threshold_pct')}")
            print(f"  exclude_non_crypto: {cfg.get('exclude_non_crypto')}")
            print(f"  leverage: {cfg.get('leverage')}")
            print()


if __name__ == "__main__":
    asyncio.run(main())
