"""Comprehensive status check: all positions, balances, traders, PnL."""
import asyncio
import sys
sys.path.insert(0, '/app')

from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import select, func

from common.db import AsyncSessionLocal
from common.models import (
    Position, PositionStatus, Trader, TraderStatus, Exchange,
    TraderTradeType, ApiKey,
)
from execution.connection_manager import get_connection_manager

async def main():
    cm = get_connection_manager()
    
    async with AsyncSessionLocal() as s:
        # ---- Traders ----
        print("=" * 60)
        print("=== TRADERS ===")
        r = await s.execute(select(Trader).order_by(Trader.name))
        traders = r.scalars().all()
        for t in traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', False)
            label = 'TESTNET' if is_testnet else 'REAL'
            lev = cfg.get('leverage', 'N/A')
            pos_pct = cfg.get('position_size_pct', 'N/A')
            max_pos = cfg.get('max_concurrent_positions', 'N/A')
            sl = cfg.get('stop_loss_pct', 'N/A')
            tp = cfg.get('take_profit_pct', 'N/A')
            micro = cfg.get('micro_profit_threshold_pct', 'N/A')
            print(f"  [{t.status}] [{label}] {t.name} ({t.exchange}) {t.trade_type}")
            print(f"    Config: lev={lev}x pos={pos_pct}% max={max_pos} SL={sl} TP={tp} micro={micro}")
        
        print()
        
        # ---- Open Positions ----
        print("=" * 60)
        print("=== OPEN POSITIONS ===")
        r = await s.execute(
            select(Position).where(Position.status == PositionStatus.open).order_by(Position.exchange, Position.trader_id)
        )
        positions = r.scalars().all()
        
        total_pnl = Decimal('0')
        testnet_pnl = Decimal('0')
        real_pnl = Decimal('0')
        
        for p in positions:
            # Determine if testnet
            trader = None
            if p.trader_id:
                r2 = await s.execute(select(Trader).where(Trader.id == p.trader_id))
                trader = r2.scalar_one_or_none()
            
            is_testnet = trader.config.get('is_testnet', False) if trader and trader.config else False
            label = 'TESTNET' if is_testnet else 'REAL'
            
            pnl = p.unrealized_pnl or Decimal('0')
            total_pnl += pnl
            if is_testnet:
                testnet_pnl += pnl
            else:
                real_pnl += pnl
            
            print(f"  [{label}] {p.exchange} {p.symbol} {p.side} amt={p.amount} entry={p.entry_price} "
                  f"mark={p.current_price} pnl={pnl} lev={p.leverage} margin={p.margin}")
        
        print(f"\n  Total PnL: {total_pnl} | Testnet: {testnet_pnl} | Real: {real_pnl}")
        
        print()
        
        # ---- Closed Positions (recent 24h) ----
        print("=" * 60)
        print("=== RECENT CLOSED POSITIONS (24h) ===")
        r = await s.execute(
            select(Position).where(
                Position.status == PositionStatus.closed,
                Position.closed_at >= func.now() - func.make_interval(0, 0, 0, 0, 0, 0, 1, 0)  # 1 day
            ).order_by(Position.closed_at.desc())
        )
        closed = r.scalars().all()
        closed_realized = Decimal('0')
        for p in closed[:20]:
            rp = p.realized_pnl or Decimal('0')
            closed_realized += rp
            print(f"  {p.exchange} {p.symbol} {p.side} realized_pnl={rp} closed={p.closed_at}")
        print(f"  Total realized (24h): {closed_realized}")
        
        print()
        
        # ---- Exchange Balances ----
        print("=" * 60)
        print("=== EXCHANGE BALANCES ===")
        for t in traders:
            if t.status not in (TraderStatus.running, TraderStatus.paused):
                continue
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet', False)
            label = 'TESTNET' if is_testnet else 'REAL'
            
            try:
                conn = await cm.get_connection(t.tenant_id, t.exchange, is_testnet=is_testnet)
                try:
                    balance = await conn.adapter.get_balance(t.exchange.value, is_testnet=is_testnet)
                    if balance:
                        usdt = balance.get('USDT', {})
                        free = float(usdt.get('free', 0) or 0)
                        total = float(usdt.get('total', 0) or 0)
                        print(f"  [{label}] {t.exchange} {t.name}: USDT free={free:.2f} total={total:.2f}")
                    else:
                        print(f"  [{label}] {t.exchange} {t.name}: balance=None")
                except Exception as e:
                    print(f"  [{label}] {t.exchange} {t.name}: balance error: {str(e)[:100]}")
                finally:
                    await conn.adapter.close()
            except Exception as e:
                print(f"  [{label}] {t.exchange} {t.name}: connection error: {str(e)[:100]}")
        
        print()
        
        # ---- Realized PnL from DB (all time) ----
        print("=" * 60)
        print("=== ALL-TIME REALIZED PNL ===")
        r = await s.execute(
            select(func.sum(Position.realized_pnl)).where(Position.status == PositionStatus.closed)
        )
        all_time = r.scalar() or Decimal('0')
        print(f"  All-time realized PnL: {all_time}")
        
        # by exchange
        r = await s.execute(
            select(Position.exchange, func.sum(Position.realized_pnl))
            .where(Position.status == PositionStatus.closed)
            .group_by(Position.exchange)
        )
        for row in r.all():
            print(f"  {row[0]}: {row[1] or Decimal('0')}")

asyncio.run(main())