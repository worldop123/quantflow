"""直接调用 TraderEngine 启动指定交易员(绕过 API 鉴权,容器内部使用)。

用法:
    docker exec -e PYTHONPATH=/app cc-backend uv run python scripts/start_trader.py <trader_id>
"""
import asyncio
import sys
import uuid


async def main() -> None:
    if len(sys.argv) < 2:
        print("用法: start_trader.py <trader_id>")
        sys.exit(1)
    trader_id = uuid.UUID(sys.argv[1])

    from ai.trader_engine import TraderEngine
    from common.db import AsyncSessionLocal
    from common.models import Trader

    from sqlalchemy import select

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Trader).where(Trader.id == trader_id))
        trader = result.scalar_one_or_none()
        if trader is None:
            print(f"交易员 {trader_id} 不存在")
            sys.exit(1)
        print(f"交易员: {trader.name} status={trader.status} exchange={trader.exchange}")

    engine = TraderEngine.get_instance()
    # 启动 worker(内部会检查状态并启动决策循环)
    await engine.start_trader(trader_id)
    print(f"已触发启动交易员 {trader_id}")


if __name__ == "__main__":
    asyncio.run(main())
