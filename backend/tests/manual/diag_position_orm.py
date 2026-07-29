"""诊断脚本:验证 Position ORM 是否正确映射 stop_loss_price/take_profit_price/protection_mode 列。

复现 _attach_protection 写入流程,看是否真的能持久化。
"""
import asyncio
import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import AsyncSessionLocal
from common.models import Position


async def main() -> None:
    pos_id = uuid.UUID("202572f4-90cc-4784-a44c-27059b4dd64e")
    async with AsyncSessionLocal() as session:
        # 显式开事务
        async with session.begin():
            result = await session.execute(
                select(Position).where(Position.id == pos_id).with_for_update()
            )
            pos = result.scalar_one_or_none()
            if pos is None:
                print(f"[DIAG] 持仓 {pos_id} 不存在")
                return

            print(f"[DIAG] 持仓加载成功 id={pos.id} symbol={pos.symbol}")
            print(f"[DIAG] 修改前: protection_mode={pos.protection_mode!r}")
            print(f"        stop_loss_price={pos.stop_loss_price!r}")
            print(f"        take_profit_price={pos.take_profit_price!r}")
            print(f"        sl_order_id={pos.sl_order_id!r}")
            print(f"        tp_order_id={pos.tp_order_id!r}")

            # 模拟 _attach_protection 的回写
            pos.protection_mode = "local_degraded"
            pos.stop_loss_price = Decimal("61178.1")
            pos.take_profit_price = Decimal("70837.8")
            pos.sl_order_id = None
            pos.tp_order_id = None

            print(f"[DIAG] 修改后(in-memory): protection_mode={pos.protection_mode!r}")
            print(f"        stop_loss_price={pos.stop_loss_price!r}")
            print(f"        take_profit_price={pos.take_profit_price!r}")

            # session.begin() 退出时自动 commit
        print("[DIAG] 事务已提交")

    # 重新打开 session 验证持久化
    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Position).where(Position.id == pos_id))
        pos = result.scalar_one_or_none()
        if pos is None:
            print("[DIAG] 重新加载失败")
            return
        print(f"[DIAG] 重新加载后: protection_mode={pos.protection_mode!r}")
        print(f"        stop_loss_price={pos.stop_loss_price!r}")
        print(f"        take_profit_price={pos.take_profit_price!r}")


if __name__ == "__main__":
    asyncio.run(main())
