"""检查全部盈亏 + 修复实盘问题"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader
from sqlalchemy import select, func
from datetime import datetime, timezone
from decimal import Decimal

async def main():
    async with AsyncSessionLocal() as s:
        print("=== DB 已实现盈亏 ===")
        r = await s.execute(
            select(
                Position.trader_id,
                func.sum(Position.realized_pnl).label('total_rpnl'),
                func.count().label('cnt')
            )
            .where(Position.status == PositionStatus.closed)
            .group_by(Position.trader_id)
        )
        for row in r.all():
            tid = str(row[0])[:8] if row[0] else 'None'
            # Get trader name
            if row[0]:
                tr = await s.execute(select(Trader).where(Trader.id == row[0]))
                t = tr.scalar_one_or_none()
                name = t.name if t else 'Unknown'
            else:
                name = 'Orphan'
            print(f"  [{name}] ({tid}): realized_pnl={row[1]}, closed={row[2]}")
        
        print("\n=== 当前持仓 ===")
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        pos = r.scalars().all()
        print(f"Open: {len(pos)}")
        total_unrealized = Decimal('0')
        for p in pos:
            tid = str(p.trader_id)[:8] if p.trader_id else 'None'
            total_unrealized += p.unrealized_pnl
            print(f"  [{p.exchange.value}] {p.symbol} {p.side} amt={p.amount} pnl={p.unrealized_pnl} trader={tid}")
        print(f"  Total unrealized: {total_unrealized}")
        
        print("\n=== OKX实盘持仓超限检查 ===")
        r = await s.execute(select(Trader).where(Trader.id == 'e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172'))
        t = r.scalar_one_or_none()
        if t:
            cfg = t.config or {}
            max_pos = cfg.get('max_concurrent_positions', 1)
            r = await s.execute(
                select(Position).where(
                    Position.trader_id == t.id,
                    Position.status == PositionStatus.open
                )
            )
            real_pos = r.scalars().all()
            print(f"  {t.name}: max_pos={max_pos}, actual={len(real_pos)}")
            if len(real_pos) > max_pos:
                print(f"  ⚠️ 超限! 需要平掉 {len(real_pos) - max_pos} 个仓位")
        
        print("\n=== 实盘平仓多余仓位 ===")
        from execution.connection_manager import get_connection_manager
        from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType
        
        cm = get_connection_manager()
        
        # Close extra OKX real positions (keep only 1)
        if len(real_pos) > 1:
            # Keep the most profitable, close the rest
            real_pos_sorted = sorted(real_pos, key=lambda p: float(p.unrealized_pnl or 0), reverse=True)
            keep = real_pos_sorted[0]
            to_close = real_pos_sorted[1:]
            
            print(f"  Keeping: {keep.symbol} {keep.side} pnl={keep.unrealized_pnl}")
            
            for p in to_close:
                try:
                    conn = await cm.get_connection(p.tenant_id, p.exchange, is_testnet=False)
                    side = OrderSide.sell if str(p.side).lower() == 'long' else OrderSide.buy
                    amt = abs(float(p.amount))
                    pos_side = 'long' if str(p.side).lower() == 'long' else 'short'
                    
                    req = OrderRequest(
                        exchange=p.exchange.value,
                        symbol=p.symbol,
                        trade_type=TradeType.futures,
                        side=side,
                        order_type=OrderType.market,
                        amount=amt,
                        position_side=pos_side,
                        reduce_only=True,
                        is_testnet=False,
                    )
                    print(f"  Closing: {p.symbol} {p.side} amt={amt}...")
                    result = await conn.adapter.create_order(req)
                    print(f"    OK: id={result.order_id} status={result.status}")
                    
                    # Mark as closed in DB
                    p.status = PositionStatus.closed
                    p.closed_at = datetime.now(tz=timezone.utc)
                    p.realized_pnl = p.unrealized_pnl
                    p.unrealized_pnl = Decimal('0')
                    await s.commit()
                except Exception as e:
                    print(f"    FAILED: {str(e)[:120]}")
        
        print("\n=== 完成 ===")

asyncio.run(main())