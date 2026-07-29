"""通过交易所 API 平仓所有实盘持仓"""
import asyncio, sys
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader
from sqlalchemy import select
from execution.connection_manager import ConnectionManager
from execution.order_manager import OrderManager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType
import logging
logging.basicConfig(level=logging.INFO)

async def main():
    conn_mgr = ConnectionManager.get_instance()
    order_mgr = OrderManager(conn_mgr)
    
    async with AsyncSessionLocal() as s:
        # Find real positions
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        positions = r.scalars().all()
        
        real_positions = []
        for p in positions:
            rt = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            t = rt.scalar_one_or_none()
            if t is None:
                continue
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', True)
            if not is_testnet:
                real_positions.append((p, t))
        
        if not real_positions:
            print('没有实盘持仓需要平仓')
            return
        
        print(f'需要平仓 {len(real_positions)} 个实盘持仓')
        
        for p, t in real_positions:
            cfg = t.config or {}
            exchange = t.exchange.value
            is_testnet = cfg.get('is_testnet', True)
            tenant_id = t.tenant_id
            
            # Determine close side
            if p.side == 'long':
                close_side = OrderSide.sell
            elif p.side == 'short':
                close_side = OrderSide.buy
            else:
                print(f'  跳过 {p.symbol}: 未知持仓方向 {p.side}')
                continue
            
            req = OrderRequest(
                exchange=exchange,
                symbol=p.symbol,
                trade_type=TradeType.futures,
                side=close_side,
                order_type=OrderType.market,
                amount=float(p.amount),
                reduce_only=True,
                is_testnet=is_testnet,
                position_side=p.side,
            )
            
            try:
                resp = await order_mgr.place_order(s, tenant_id, req, trader_id=t.id)
                await s.commit()
                if resp and resp.status == 'filled':
                    print(f'  [OK] {p.symbol} {p.side} amt={p.amount}: 已平仓')
                elif resp:
                    print(f'  [PENDING] {p.symbol} {p.side} amt={p.amount}: status={resp.status}')
                else:
                    print(f'  [FAIL] {p.symbol} {p.side} amt={p.amount}: 下单失败')
            except Exception as e:
                print(f'  [ERROR] {p.symbol} {p.side} amt={p.amount}: {e}')

asyncio.run(main())