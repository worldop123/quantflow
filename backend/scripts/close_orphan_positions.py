"""立即平掉 Binance 实盘残留孤儿持仓(止血)。

这些持仓(0G 262 + SOL 0.52)是 trader 73e71cda 之前开仓后系统平仓未真正成交的残留,
导致 ghost_patrol 反复接管/误判,每 30s 产生通知风暴 + 亏损。
手动下市价 reduceOnly 反向单平掉,消除循环源头。
"""
import asyncio
import os
import uuid

from common.db import AsyncSessionLocal
from common.models import Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import OrderSide, OrderType, TradeType
from sqlalchemy import select
from common.models import Position, PositionStatus


async def close_orphan(symbol: str, amount: float, side: str, conn) -> None:
    """下市价 reduceOnly 反向单平仓(直接用底层 ccxt,确保 reduceOnly 生效)。

    long -> sell, short -> buy。reduceOnly=True 确保只平仓不开新仓。
    """
    close_side = "sell" if side == "long" else "buy"
    cid = f"orphan{symbol.split('/')[0].lower()}{int(asyncio.get_event_loop().time()*1000)}"[:30]
    print(f"  平仓 {symbol}: side={side} amount={amount} -> order_side={close_side} reduceOnly=True")
    try:
        ccxt_inst = conn.adapter._ccxt
        raw = await ccxt_inst.create_order(
            symbol=symbol,
            type="market",
            side=close_side,
            amount=amount,
            price=None,
            params={"reduceOnly": True, "clientOrderId": cid},
        )
        filled = raw.get("filled") or 0
        avg = raw.get("average")
        print(f"    ✓ 成交: filled={filled} avg_price={avg} id={raw.get('id')}")
    except Exception as e:
        print(f"    ✗ 失败: {type(e).__name__}: {e}")


async def main():
    tenant_id = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")
    cm = get_connection_manager()
    conn = await cm.get_connection(tenant_id, Exchange.binance, False)

    # 1. 拉取交易所真实持仓
    print("========== 平仓前交易所持仓 ==========")
    positions = await conn.adapter.get_positions("binance", TradeType.futures)
    open_pos = [p for p in positions if p.amount and float(p.amount) != 0]
    print(f"开仓数: {len(open_pos)}")
    for p in open_pos:
        print(f"  {p.symbol} side={p.side} amt={p.amount} entry={p.entry_price} uPnL={p.unrealized_pnl}")

    if not open_pos:
        print("无持仓,无需平仓")
        return

    # 2. 逐个平仓
    print("\n========== 执行平仓 ==========")
    for p in open_pos:
        await close_orphan(p.symbol, float(p.amount), (p.side or "long").lower(), conn)
        await asyncio.sleep(1)

    # 3. 等待 3 秒后验证
    await asyncio.sleep(3)
    print("\n========== 平仓后验证 ==========")
    positions2 = await conn.adapter.get_positions("binance", TradeType.futures)
    open_pos2 = [p for p in positions2 if p.amount and float(p.amount) != 0]
    print(f"剩余开仓数: {len(open_pos2)}")
    for p in open_pos2:
        print(f"  {p.symbol} side={p.side} amt={p.amount}")

    # 4. 把本地 NULL trader_id 的 open 持仓标 closed(清理本地幽灵)
    print("\n========== 清理本地 NULL trader_id 持仓 ==========")
    from datetime import datetime, timezone
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Position).where(
                Position.tenant_id == tenant_id,
                Position.exchange == Exchange.binance,
                Position.trader_id.is_(None),
                Position.status == PositionStatus.open,
            )
        )
        orphans = result.scalars().all()
        print(f"本地 NULL trader_id open 持仓: {len(orphans)} 个")
        for o in orphans:
            print(f"  标记 closed: {o.symbol} amount={o.amount}")
            o.status = PositionStatus.closed
            o.closed_at = datetime.now(tz=timezone.utc)
        await session.commit()

    print("\n止血完成。")


if __name__ == "__main__":
    asyncio.run(main())
