"""平仓所有实盘持仓 + 检查余额"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, Position, PositionStatus, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType
from sqlalchemy import select

async def main():
    cm = get_connection_manager()
    
    # First check balances
    print("=== CHECKING BALANCES ===")
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader).where(Trader.status == 'running'))
        traders = r.scalars().all()
        
        for t in traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', False)
            label = 'TESTNET' if is_testnet else 'REAL'
            try:
                conn = await cm.get_connection(t.tenant_id, t.exchange, is_testnet=is_testnet)
                # Try different methods to get balance
                try:
                    bal = await conn.adapter.get_balance()
                except Exception:
                    bal = {}
                usdt = bal.get('USDT', {}) if isinstance(bal, dict) else {}
                free = float(usdt.get('free', 0) or 0)
                used = float(usdt.get('used', 0) or 0)
                total = float(usdt.get('total', 0) or 0)
                print(f'[{label}] {t.exchange.value} {t.name}: free={free:.2f} used={used:.2f} total={total:.2f} USDT')
            except Exception as e:
                print(f'[{label}] {t.exchange.value} {t.name}: ERROR - {str(e)[:120]}')
    
    # Close all real positions
    print("\n=== CLOSING REAL POSITIONS ===")
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        all_positions = r.scalars().all()
        
        # Filter to real positions only (trader with is_testnet=False)
        real_positions = []
        for p in all_positions:
            if p.trader_id:
                tr = await s.execute(select(Trader).where(Trader.id == p.trader_id))
                trader = tr.scalar_one_or_none()
                if trader:
                    cfg = trader.config or {}
                    is_testnet = cfg.get('is_testnet', False)
                    if not is_testnet:
                        real_positions.append((p, trader))
        
        print(f"Real positions to close: {len(real_positions)}")
        
        for p, trader in real_positions:
            cfg = trader.config or {}
            is_testnet = cfg.get('is_testnet', False)
            try:
                conn = await cm.get_connection(p.tenant_id, p.exchange, is_testnet=is_testnet)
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
                    is_testnet=is_testnet,
                )
                print(f"Closing: {p.symbol} {p.side} amt={amt}...")
                result = await conn.adapter.create_order(req)
                print(f"  Result: id={result.order_id} status={result.status}")
            except Exception as e:
                print(f"  FAILED {p.symbol}: {str(e)[:120]}")
    
    print("\n=== DONE ===")

asyncio.run(main())