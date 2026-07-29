"""立即对账幽灵持仓:检查 DB open 持仓在交易所是否真实存在。

若交易所无持仓但 DB 仍 open,立即标记 closed + 计算估算 realized_pnl。
不等待 ghost_patrol 的 3 次确认,立即生效。

2026-07-28:修复 LocalStopMonitor 平仓后 DB 未更新的遗留持仓。
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

from sqlalchemy import select, update

from common.db import AsyncSessionLocal
from common.models import (
    ApiKey,
    Exchange,
    Position,
    PositionStatus,
    Trader,
)
from execution.connection_manager import get_connection_manager

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")


async def reconcile_exchange(exchange: Exchange, is_testnet: bool) -> None:
    """对账单个交易所的 open 持仓。"""
    cm = get_connection_manager()
    conn = await cm.get_connection(TENANT_ID, exchange, is_testnet=is_testnet)
    ccxt_inst = conn.adapter._ccxt  # noqa: SLF001
    ccxt_inst.options["defaultType"] = "swap"

    # 加载该交易所所有实盘 open 持仓
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Position).join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(
                Position.tenant_id == TENANT_ID,
                Position.exchange == exchange,
                Position.status == PositionStatus.open,
                ApiKey.is_testnet.is_(is_testnet),
            )
        )
        positions = result.scalars().all()

    if not positions:
        print(f"[{exchange.value} testnet={is_testnet}] 无 open 持仓")
        await ccxt_inst.close()
        return

    print(f"[{exchange.value} testnet={is_testnet}] 检查 {len(positions)} 个 open 持仓")

    # 获取交易所实际持仓
    try:
        exchange_positions = await ccxt_inst.fetch_positions()
        exchange_symbols = {
            p.get("symbol") for p in exchange_positions
            if p and p.get("contracts") and float(p.get("contracts", 0)) > 0
        }
        print(f"  交易所实际持仓: {exchange_symbols}")
    except Exception as exc:
        print(f"  获取交易所持仓失败: {exc}")
        await ccxt_inst.close()
        return

    # 检查每个 DB open 持仓
    closed_count = 0
    for pos in positions:
        # ccxt symbol 格式可能不同,做兼容匹配
        pos_symbol = pos.symbol
        # 检查是否在交易所持仓中
        in_exchange = pos_symbol in exchange_symbols
        if not in_exchange:
            # 尝试去掉 :USDT 后缀匹配
            base_symbol = pos_symbol.split(":")[0]
            in_exchange = any(
                base_symbol in s or s in pos_symbol
                for s in exchange_symbols
            )

        if not in_exchange:
            # 交易所无此持仓 -> DB 幽灵,标记 closed
            # 获取最新价估算 realized_pnl
            try:
                ticker = await ccxt_inst.fetch_ticker(pos_symbol)
                last_price = float(ticker["last"])
            except Exception:
                last_price = float(pos.current_price or pos.entry_price or 0)

            entry_price = float(pos.entry_price or 0)
            amount = float(pos.amount or 0)
            side = pos.side or "long"

            if entry_price > 0 and last_price > 0:
                if side == "long":
                    est_pnl = (last_price - entry_price) * amount
                else:
                    est_pnl = (entry_price - last_price) * amount
            else:
                est_pnl = 0.0

            print(
                f"  ✗ GHOST {pos_symbol}: DB=open 交易所=无 -> 标记 closed "
                f"est_pnl={est_pnl:+.4f} (entry={entry_price} last={last_price})"
            )

            async with AsyncSessionLocal() as session:
                stmt = (
                    update(Position)
                    .where(Position.id == pos.id)
                    .values(
                        status=PositionStatus.closed,
                        closed_at=datetime.now(tz=timezone.utc),
                        is_ghost=True,
                        realized_pnl=est_pnl,
                        current_price=last_price,
                        unrealized_pnl=0.0,
                    )
                )
                await session.execute(stmt)
                await session.commit()
            closed_count += 1
        else:
            print(f"  ✓ OK    {pos_symbol}: DB=open 交易所=有持仓")

    print(f"  清理完成: {closed_count} 个幽灵持仓已标记 closed")
    await ccxt_inst.close()


async def main() -> None:
    print("=" * 70)
    print("幽灵持仓立即对账(不等待 ghost_patrol 3 次确认)")
    print("=" * 70)

    # 对账两个实盘交易所
    await reconcile_exchange(Exchange.binance, is_testnet=False)
    await reconcile_exchange(Exchange.okx, is_testnet=False)

    print("\n对账完成。")


if __name__ == "__main__":
    asyncio.run(main())
