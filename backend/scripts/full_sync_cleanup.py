"""Complete sync: verify exchange vs DB, clean all ghosts, close losing positions."""
import asyncio
import sys
sys.path.insert(0, '/app')

from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import (
    Position, PositionStatus, Trader, TraderStatus, Exchange,
)
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType

async def sync_positions_for_trader(session, cm, trader_name, exchange, is_testnet):
    """Sync DB positions with exchange for a specific trader."""
    r = await session.execute(select(Trader).where(Trader.name == trader_name))
    trader = r.scalar_one_or_none()
    if not trader:
        print(f"  Trader '{trader_name}' not found")
        return
    
    label = 'TESTNET' if is_testnet else 'REAL'
    print(f"\n--- [{label}] {trader_name} ({exchange}) ---")
    
    # Get exchange positions
    try:
        conn = await cm.get_connection(trader.tenant_id, exchange, is_testnet=is_testnet)
        try:
            exchange_positions = await conn.adapter.get_positions(exchange.value, TradeType.futures)
            exchange_by_symbol = {}
            for p in (exchange_positions or []):
                exchange_by_symbol[p.symbol] = p
            print(f"  Exchange: {len(exchange_by_symbol)} positions")
            for sym, p in exchange_by_symbol.items():
                print(f"    {sym} {p.side} amt={p.amount} pnl={p.unrealized_pnl}")
        finally:
            await conn.adapter.close()
    except Exception as e:
        print(f"  Exchange fetch error: {str(e)[:150]}")
        exchange_by_symbol = {}
    
    # Get DB positions
    r = await session.execute(
        select(Position).where(
            Position.trader_id == trader.id,
            Position.status == PositionStatus.open
        )
    )
    db_positions = r.scalars().all()
    print(f"  DB: {len(db_positions)} positions")
    for p in db_positions:
        pnl = p.unrealized_pnl or Decimal('0')
        in_exchange = "✓" if p.symbol in exchange_by_symbol else "✗ GHOST"
        print(f"    {p.symbol} {p.side} amt={p.amount} pnl={pnl} {in_exchange}")
    
    # Clean ghosts: DB has but exchange doesn't
    ghosts_cleaned = 0
    for p in db_positions:
        if p.symbol not in exchange_by_symbol:
            print(f"  Cleaning ghost: {p.symbol} (pnl={p.unrealized_pnl})")
            p.status = PositionStatus.closed
            p.closed_at = datetime.now(tz=timezone.utc)
            p.realized_pnl = p.unrealized_pnl
            p.unrealized_pnl = Decimal('0')
            ghosts_cleaned += 1
    
    if ghosts_cleaned:
        await session.commit()
        print(f"  Cleaned {ghosts_cleaned} ghosts")
    
    # Close losing positions on exchange
    if exchange_by_symbol:
        try:
            conn = await cm.get_connection(trader.tenant_id, exchange, is_testnet=is_testnet)
            try:
                for sym, p in exchange_by_symbol.items():
                    pnl = float(p.unrealized_pnl or 0)
                    side = str(p.side).lower()
                    amt = abs(float(p.amount))
                    pos_side = 'long' if side == 'long' else 'short'
                    close_side = OrderSide.sell if side == 'long' else OrderSide.buy
                    
                    req = OrderRequest(
                        exchange=exchange.value,
                        symbol=sym,
                        trade_type=TradeType.futures,
                        side=close_side,
                        order_type=OrderType.market,
                        amount=amt,
                        position_side=pos_side,
                        reduce_only=True,
                        is_testnet=is_testnet,
                    )
                    
                    # Close ALL positions (both winning and losing) for real accounts
                    # to start fresh with clean state
                    if not is_testnet:
                        print(f"  Closing REAL position: {sym} {side} pnl={pnl:.4f}")
                        try:
                            result = await conn.adapter.create_order(req)
                            print(f"    OK: id={result.order_id} status={result.status}")
                        except Exception as e:
                            print(f"    FAILED: {str(e)[:150]}")
                    elif pnl < 0:
                        # For testnet, only close losing positions
                        print(f"  Closing TESTNET losing: {sym} {side} pnl={pnl:.4f}")
                        try:
                            result = await conn.adapter.create_order(req)
                            print(f"    OK: id={result.order_id} status={result.status}")
                        except Exception as e:
                            print(f"    FAILED: {str(e)[:150]}")
            finally:
                await conn.adapter.close()
        except Exception as e:
            print(f"  Close error: {str(e)[:150]}")
    
    return trader

async def main():
    cm = get_connection_manager()
    
    async with AsyncSessionLocal() as s:
        print("=" * 60)
        print("=== FULL POSITION SYNC & CLEANUP ===")
        
        # 1. Real OKX
        await sync_positions_for_trader(s, cm, '实盘合约AI-OKX-BTC', Exchange.okx, False)
        
        # 2. Real Binance
        await sync_positions_for_trader(s, cm, '实盘合约AI-Binance-BTC', Exchange.binance, False)
        
        # 3. Testnet OKX
        await sync_positions_for_trader(s, cm, 'OKX 模拟盘合约', Exchange.okx, True)
        
        # 4. Testnet Binance
        await sync_positions_for_trader(s, cm, 'Binance 模拟盘合约', Exchange.binance, True)
        
        # ---- Final Verification ----
        print("\n" + "=" * 60)
        print("=== FINAL STATE ===")
        
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open)
        )
        all_pos = r.scalars().all()
        print(f"All open positions: {len(all_pos)}")
        for p in all_pos:
            r2 = await s.execute(select(Trader).where(Trader.id == p.trader_id))
            t = r2.scalar_one_or_none()
            tname = t.name if t else 'NONE'
            is_testnet = t.config.get('is_testnet', False) if t and t.config else False
            label = 'TESTNET' if is_testnet else 'REAL'
            print(f"  [{label}] {p.exchange} {p.symbol} {p.side} pnl={p.unrealized_pnl} trader={tname}")

asyncio.run(main())