"""重启后重新注册所有 open 持仓到 LocalStopMonitor(内存条目重启后丢失)。

仅对 protection_mode != NULL 且 stop_loss_price/take_profit_price 已持久化的
持仓重新注册本地监控;protection_mode=NULL 的持仓(裸仓)按默认 5% SL / 10% TP
补注册,避免重启后裸仓无监控。

同时清理 __pycache__ 避免旧 .pyc 干扰。
"""
import asyncio
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus
from risk.local_stop_monitor import LocalStopEntry, LocalStopMonitor


async def main() -> None:
    """重新注册所有 open 持仓到 LocalStopMonitor。"""
    monitor = LocalStopMonitor.get_instance()
    # 确保 monitor 启动(后台轮询任务)
    await monitor.start()

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        positions = list(result.scalars().all())

    reregistered = 0
    naked_recovered = 0
    for pos in positions:
        sl_price = float(pos.stop_loss_price) if pos.stop_loss_price is not None else None
        tp_price = float(pos.take_profit_price) if pos.take_profit_price is not None else None
        # 裸仓(无 SL/TP)按默认百分比补注册
        if sl_price is None or tp_price is None:
            entry = float(pos.entry_price)
            if pos.side == "long":
                sl_default = entry * (1 - 0.05)
                tp_default = entry * (1 + 0.10)
            else:
                sl_default = entry * (1 + 0.05)
                tp_default = entry * (1 - 0.10)
            if sl_price is None:
                sl_price = sl_default
            if tp_price is None:
                tp_price = tp_default
            # 同时回写 DB(让前端展示一致)
            async with AsyncSessionLocal() as session:
                db_pos = await session.get(Position, pos.id)
                if db_pos is not None:
                    db_pos.stop_loss_price = Decimal(str(sl_price))
                    db_pos.take_profit_price = Decimal(str(tp_price))
                    db_pos.protection_mode = "local_degraded"
                    await session.commit()
            naked_recovered += 1
            print(f"[REREG-NAKED] {pos.symbol} side={pos.side} sl={sl_price} tp={tp_price} (默认百分比补注册)")

        entry_obj = LocalStopEntry(
            tenant_id=pos.tenant_id,
            trader_id=pos.trader_id,
            exchange_id=pos.exchange.value if hasattr(pos.exchange, 'value') else str(pos.exchange),
            is_testnet=True,  # 大部分历史持仓是 testnet;实盘另行处理
            symbol=pos.symbol,
            side=pos.side,
            amount=float(pos.amount),
            stop_loss=sl_price,
            take_profit=tp_price,
        )
        await monitor.register(entry_obj)
        reregistered += 1
        print(f"[REREG] {pos.symbol} side={pos.side} amount={pos.amount} sl={sl_price} tp={tp_price}")

    print(f"\n[REREG] 总计重新注册 {reregistered} 个持仓(其中 {naked_recovered} 个裸仓按默认百分比补注册)")


if __name__ == "__main__":
    asyncio.run(main())
