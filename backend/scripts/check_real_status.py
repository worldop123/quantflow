"""Fix script: check positions with trader mapping, fix real overlimit."""
import asyncio
import sys
sys.path.insert(0, '/app')

from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import select, func, text

from common.db import AsyncSessionLocal
from common.models import (
    Position, PositionStatus, Trader, TraderStatus, Exchange,
    TraderTradeType,
)
from execution.connection_manager import get_connection_manager

async def main():
    cm = get_connection_manager()
    
    async with AsyncSessionLocal() as s:
        # ---- Open Positions with trader info ----
        print("=" * 60)
        print("=== OPEN POSITIONS (with trader mapping) ===")
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open).order_by(Position.exchange, Position.trader_id)
        )
        positions = r.scalars().all()
        
        real_pnl = Decimal('0')
        testnet_pnl = Decimal('0')
        total_pnl = Decimal('0')
        
        for p in positions:
            trader = None
            if p.trader_id:
                r2 = await s.execute(select(Trader).where(Trader.id == p.trader_id))
                trader = r2.scalar_one_or_none()
            
            is_testnet = trader.config.get('is_testnet', False) if trader and trader.config else False
            label = 'TESTNET' if is_testnet else 'REAL'
            tname = trader.name if trader else 'NONE'
            
            pnl = p.unrealized_pnl or Decimal('0')
            total_pnl += pnl
            if is_testnet:
                testnet_pnl += pnl
            else:
                real_pnl += pnl
            
            print(f"  [{label}] {p.exchange} {p.symbol} {p.side} amt={p.amount} "
                  f"entry={p.entry_price} mark={p.current_price} pnl={pnl} "
                  f"lev={p.leverage} margin={p.margin} trader={tname} "
                  f"ghost={p.is_ghost}")
        
        print(f"\n  Total: {total_pnl} | TESTNET: {testnet_pnl} | REAL: {real_pnl}")
        
        # ---- Real positions per trader ----
        print()
        print("=" * 60)
        print("=== REAL POSITIONS BY TRADER ===")
        for t_name in ['实盘合约AI-OKX-BTC', '实盘合约AI-Binance-BTC']:
            r = await s.execute(select(Trader).where(Trader.name == t_name))
            trader = r.scalar_one_or_none()
            if not trader:
                print(f"  Trader '{t_name}' not found")
                continue
            
            cfg = trader.config or {}
            max_pos = cfg.get('max_concurrent_positions', 1)
            
            r = await s.execute(
                select(Position).where(
                    Position.trader_id == trader.id,
                    Position.status == PositionStatus.open
                )
            )
            pos = r.scalars().all()
            
            print(f"  {t_name} (max={max_pos}): {len(pos)} positions")
            total = Decimal('0')
            for p in pos:
                pnl = p.unrealized_pnl or Decimal('0')
                total += pnl
                print(f"    {p.symbol} {p.side} amt={p.amount} entry={p.entry_price} "
                      f"mark={p.current_price} pnl={pnl} ghost={p.is_ghost}")
            print(f"    Total: {total}")
            
            if len(pos) > max_pos:
                print(f"  *** OVERLIMIT: {len(pos)} > {max_pos} ***")
        
        print()
        
        # ---- Check exchange-side real positions ----
        print("=" * 60)
        print("=== EXCHANGE-SIDE REAL POSITIONS ===")
        for t_name in ['实盘合约AI-OKX-BTC', '实盘合约AI-Binance-BTC']:
            r = await s.execute(select(Trader).where(Trader.name == t_name))
            trader = r.scalar_one_or_none()
            if not trader:
                continue
            
            cfg = trader.config or {}
            try:
                conn = await cm.get_connection(trader.tenant_id, trader.exchange, is_testnet=False)
                try:
                    positions = await conn.adapter.get_positions(trader.exchange.value, 'futures')
                    print(f"  {t_name} ({trader.exchange}): {len(positions) if positions else 0} positions")
                    if positions:
                        total_pnl = 0.0
                        for p in positions:
                            pnl = float(p.unrealized_pnl or 0)
                            total_pnl += pnl
                            print(f"    {p.symbol} {p.side} amt={p.amount} entry={p.entry_price} "
                                  f"mark={p.mark_price} pnl={pnl:.4f} margin={p.margin}")
                        print(f"    Exchange Total: {total_pnl:.4f}")
                finally:
                    await conn.adapter.close()
            except Exception as e:
                print(f"  {t_name}: error: {str(e)[:150]}")
        
        print()
        
        # ---- Realized PnL (all time) ----
        print("=" * 60)
        print("=== ALL-TIME REALIZED PNL ===")
        r = await s.execute(
            select(func.sum(Position.realized_pnl)).where(Position.status == PositionStatus.closed)
        )
        all_time = r.scalar() or Decimal('0')
        print(f"  Total: {all_time}")
        
        # by exchange
        r = await s.execute(
            select(Position.exchange, func.sum(Position.realized_pnl))
            .where(Position.status == PositionStatus.closed)
            .group_by(Position.exchange)
        )
        for row in r.all():
            print(f"  {row[0]}: {row[1] or Decimal('0')}")

asyncio.run(main())