"""v17 全面修复 Part 2 —— 平仓 + 重启

平掉所有实盘持仓 + OKX模拟盘亏损持仓，释放保证金，重置回撤
"""
import asyncio, sys, uuid
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, Position, PositionStatus, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType
from sqlalchemy import select
from datetime import datetime, timezone


async def close_positions_for_trader(trader_id: uuid.UUID, is_testnet: bool, label: str):
    """平掉指定交易员的所有持仓"""
    cm = get_connection_manager()
    closed = []
    
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position).where(
                Position.status == PositionStatus.open,
                Position.trader_id == trader_id,
            )
        )
        positions = r.scalars().all()
        print(f"\n{label}: {len(positions)} 个持仓")
        
        if not positions:
            return closed
        
        for p in positions:
            try:
                conn = await cm.get_connection(
                    p.tenant_id, p.exchange, is_testnet=is_testnet
                )
                side = OrderSide.sell if p.side == "long" else OrderSide.buy
                amt = float(p.amount)
                pos_side = "long" if p.side == "long" else "short"
                
                req = OrderRequest(
                    exchange=p.exchange.value,
                    symbol=p.symbol,
                    trade_type=TradeType.futures,
                    side=side,
                    order_type=OrderType.market,
                    amount=abs(amt),
                    position_side=pos_side,
                    reduce_only=True,
                    is_testnet=is_testnet,
                )
                print(f"  平仓: {p.symbol} {p.side} amt={amt}...")
                result = await conn.adapter.create_order(req)
                print(f"    结果: {result.order_id if hasattr(result, 'order_id') else result}")
                closed.append(p.symbol)
            except Exception as e:
                print(f"    平仓失败 {p.symbol}: {e}")
    
    return closed


async def main():
    print("=" * 60)
    print("v17 全面修复 Part 2 —— 平仓")
    print("=" * 60)
    
    # 1. 平掉实盘持仓
    real_traders = [
        (uuid.UUID("73e71cda-f333-4802-9d94-818f4d8d6d84"), False, "Binance 实盘"),
        (uuid.UUID("e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172"), False, "OKX 实盘"),
    ]
    
    for tid, is_test, label in real_traders:
        await close_positions_for_trader(tid, is_test, label)
    
    # 2. 平掉 OKX 模拟盘持仓(亏损持仓，平掉后重置回撤)
    paper_traders = [
        (uuid.UUID("71c3edac-7340-4b93-adbb-2c4e1c416379"), True, "OKX 模拟盘"),
    ]
    
    for tid, is_test, label in paper_traders:
        await close_positions_for_trader(tid, is_test, label)
    
    print("\n" + "=" * 60)
    print("平仓完成!")
    print("=" * 60)


asyncio.run(main())