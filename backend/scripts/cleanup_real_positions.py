"""Clean ghost positions and close real losing positions."""
import asyncio
import sys
sys.path.insert(0, '/app')

from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import (
    Position, PositionStatus, Trader, Exchange,
)
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType

async def main():
    cm = get_connection_manager()
    
    async with AsyncSessionLocal() as s:
        # ---- 1. Clean GHOST positions on REAL OKX ----
        print("=" * 60)
        print("=== CLEANING GHOST POSITIONS (REAL OKX) ===")
        
        r = await s.execute(select(Trader).where(Trader.name == '实盘合约AI-OKX-BTC'))
        real_okx_trader = r.scalar_one_or_none()
        
        if real_okx_trader:
            conn = await cm.get_connection(real_okx_trader.tenant_id, Exchange.okx, is_testnet=False)
            try:
                exchange_positions = await conn.adapter.get_positions('okx', TradeType.futures)
                exchange_symbols = {p.symbol for p in (exchange_positions or [])}
                print(f"  Exchange symbols: {exchange_symbols}")
            finally:
                await conn.adapter.close()
            
            r = await s.execute(
                select(Position).where(
                    Position.trader_id == real_okx_trader.id,
                    Position.status == PositionStatus.open
                )
            )
            db_positions = r.scalars().all()
            
            for p in db_positions:
                if p.symbol in exchange_symbols:
                    print(f"  KEEP: {p.symbol} {p.side} (exists on exchange, pnl={p.unrealized_pnl})")
                else:
                    print(f"  GHOST: {p.symbol} {p.side} pnl={p.unrealized_pnl} - marking closed")
                    p.status = PositionStatus.closed
                    p.closed_at = datetime.now(tz=timezone.utc)
                    p.realized_pnl = p.unrealized_pnl
                    p.unrealized_pnl = Decimal('0')
            
            await s.commit()
            print("  Ghost cleanup done!")
        
        # ---- 2. Clean GHOST on REAL Binance ----
        print()
        print("=" * 60)
        print("=== CLEANING GHOST POSITIONS (REAL BINANCE) ===")
        
        r = await s.execute(select(Trader).where(Trader.name == '实盘合约AI-Binance-BTC'))
        real_bn_trader = r.scalar_one_or_none()
        
        if real_bn_trader:
            conn = await cm.get_connection(real_bn_trader.tenant_id, Exchange.binance, is_testnet=False)
            try:
                exchange_positions = await conn.adapter.get_positions('binance', TradeType.futures)
                exchange_symbols = {p.symbol for p in (exchange_positions or [])}
                print(f"  Exchange symbols: {exchange_symbols}")
            finally:
                await conn.adapter.close()
            
            r = await s.execute(
                select(Position).where(
                    Position.trader_id == real_bn_trader.id,
                    Position.status == PositionStatus.open
                )
            )
            db_positions = r.scalars().all()
            
            for p in db_positions:
                if p.symbol in exchange_symbols:
                    print(f"  KEEP: {p.symbol} {p.side} (exists on exchange, pnl={p.unrealized_pnl})")
                else:
                    print(f"  GHOST: {p.symbol} {p.side} pnl={p.unrealized_pnl} - marking closed")
                    p.status = PositionStatus.closed
                    p.closed_at = datetime.now(tz=timezone.utc)
                    p.realized_pnl = p.unrealized_pnl
                    p.unrealized_pnl = Decimal('0')
            
            await s.commit()
            print("  Ghost cleanup done!")
        
        # ---- 3. Close real losing positions ----
        print()
        print("=" * 60)
        print("=== CLOSING REAL LOSING POSITIONS ===")
        
        # OKX Real: ACT short
        try:
            conn = await cm.get_connection(real_okx_trader.tenant_id, Exchange.okx, is_testnet=False)
            try:
                positions = await conn.adapter.get_positions('okx', TradeType.futures)
                for p in (positions or []):
                    pnl = float(p.unrealized_pnl or 0)
                    side = str(p.side).lower()
                    amt = abs(float(p.amount))
                    pos_side = 'long' if side == 'long' else 'short'
                    
                    print(f"  OKX REAL: {p.symbol} {p.side} pnl={pnl:.4f} amt={amt}")
                    
                    close_side = OrderSide.sell if side == 'long' else OrderSide.buy
                    req = OrderRequest(
                        exchange='okx',
                        symbol=p.symbol,
                        trade_type=TradeType.futures,
                        side=close_side,
                        order_type=OrderType.market,
                        amount=amt,
                        position_side=pos_side,
                        reduce_only=True,
                        is_testnet=False,
                    )
                    
                    if pnl < 0:
                        print(f"    Closing losing position...")
                    else:
                        print(f"    Taking profit (+{pnl:.4f})...")
                    
                    try:
                        result = await conn.adapter.create_order(req)
                        print(f"    OK: id={result.order_id} status={result.status}")
                    except Exception as e:
                        print(f"    FAILED: {str(e)[:150]}")
            finally:
                await conn.adapter.close()
        except Exception as e:
            print(f"  OKX real error: {str(e)[:150]}")
        
        # Binance Real: 1000LUNC long
        try:
            conn = await cm.get_connection(real_bn_trader.tenant_id, Exchange.binance, is_testnet=False)
            try:
                positions = await conn.adapter.get_positions('binance', TradeType.futures)
                for p in (positions or []):
                    pnl = float(p.unrealized_pnl or 0)
                    side = str(p.side).lower()
                    amt = abs(float(p.amount))
                    pos_side = 'long' if side == 'long' else 'short'
                    
                    print(f"  BINANCE REAL: {p.symbol} {p.side} pnl={pnl:.4f} amt={amt}")
                    
                    close_side = OrderSide.sell if side == 'long' else OrderSide.buy
                    req = OrderRequest(
                        exchange='binance',
                        symbol=p.symbol,
                        trade_type=TradeType.futures,
                        side=close_side,
                        order_type=OrderType.market,
                        amount=amt,
                        position_side=pos_side,
                        reduce_only=True,
                        is_testnet=False,
                    )
                    
                    if pnl < 0:
                        print(f"    Closing losing position...")
                    else:
                        print(f"    Taking profit (+{pnl:.4f})...")
                    
                    try:
                        result = await conn.adapter.create_order(req)
                        print(f"    OK: id={result.order_id} status={result.status}")
                    except Exception as e:
                        print(f"    FAILED: {str(e)[:150]}")
            finally:
                await conn.adapter.close()
        except Exception as e:
            print(f"  Binance real error: {str(e)[:150]}")
        
        # ---- 4. Verify cleanup ----
        print()
        print("=" * 60)
        print("=== POST-CLEANUP VERIFICATION ===")
        
        for trader_name in ['实盘合约AI-OKX-BTC', '实盘合约AI-Binance-BTC']:
            r = await s.execute(select(Trader).where(Trader.name == trader_name))
            trader = r.scalar_one_or_none()
            if not trader:
                continue
            
            r = await s.execute(
                select(Position).where(
                    Position.trader_id == trader.id,
                    Position.status == PositionStatus.open
                )
            )
            pos = r.scalars().all()
            print(f"  {trader_name}: {len(pos)} open positions")
            for p in pos:
                print(f"    {p.symbol} {p.side} pnl={p.unrealized_pnl}")

asyncio.run(main())