"""查看近期已平仓的实盘持仓,定位亏损来源。"""
from __future__ import annotations

import asyncio

from sqlalchemy import desc, select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Position, PositionStatus, Trader


async def main() -> None:
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(
                ApiKey.is_testnet.is_(False),
                Position.status == PositionStatus.closed,
            )
            .order_by(desc(Position.closed_at))
            .limit(25)
        )
        print(
            f"{'ex':<8} | {'symbol':<24} | {'side':<5} | {'entry':>11} | "
            f"{'close':>11} | {'realized':>10} | {'ghost':<5} | {'closed_at':<20}"
        )
        print("-" * 110)
        for pos, trader in result.all():
            ex = trader.exchange.value
            print(
                f"{ex:<8} | {pos.symbol:<24} | {pos.side:<5} | "
                f"{float(pos.entry_price or 0):>11.5f} | "
                f"{float(pos.current_price or 0):>11.5f} | "
                f"{float(pos.realized_pnl or 0):>+10.4f} | "
                f"{str(pos.is_ghost):<5} | {str(pos.closed_at)[:19]:<20}"
            )


if __name__ == "__main__":
    asyncio.run(main())
