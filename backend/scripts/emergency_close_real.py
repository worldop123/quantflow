"""Emergency: close all real positions + audit fund flow."""
import asyncio, sys
sys.path.insert(0, '/app')

from datetime import datetime, timezone, timedelta
from decimal import Decimal
from sqlalchemy import select, func
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType, OrderRequest, OrderSide, OrderType

async def main():
    cm = get_connection_manager()
    async with AsyncSessionLocal() as s:
        # 1. Close ALL real positions immediately
        print('=' * 60)
        print('=== CLOSING ALL REAL POSITIONS ===')
        for name, exc in [('实盘合约AI-OKX-BTC', Exchange.okx), ('实盘合约AI-Binance-BTC', Exchange.binance)]:
            r = await s.execute(select(Trader).where(Trader.name == name))
            t = r.scalar_one_or_none()
            if not t: continue
            try:
                conn = await cm.get_connection(t.tenant_id, exc, is_testnet=False)
                try:
                    pos = await conn.adapter.get_positions(exc.value, TradeType.futures)
                    if not pos:
                        print(f'{name}: no positions')
                        continue
                    for p in pos:
                        side = str(p.side).lower()
                        amt = abs(float(p.amount))
                        pos_side = 'long' if side == 'long' else 'short'
                        close_side = OrderSide.sell if side == 'long' else OrderSide.buy
                        pnl = float(p.unrealized_pnl or 0)
                        req = OrderRequest(
                            exchange=exc.value, symbol=p.symbol, trade_type=TradeType.futures,
                            side=close_side, order_type=OrderType.market, amount=amt,
                            position_side=pos_side, reduce_only=True, is_testnet=False,
                        )
                        print(f'  {name}: closing {p.symbol} {side} pnl={pnl:.4f}...')
                        try:
                            result = await conn.adapter.create_order(req)
                            print(f'    OK: id={result.order_id} status={result.status}')
                        except Exception as e:
                            print(f'    FAILED: {str(e)[:200]}')
                finally:
                    await conn.adapter.close()
            except Exception as e:
                print(f'  {name}: ERROR {str(e)[:200]}')
        
        # 2. Audit realized PnL - where did the money go?
        print()
        print('=' * 60)
        print('=== FUND AUDIT: ALL REALIZED PNL ===')
        r = await s.execute(
            select(Position.exchange, func.sum(Position.realized_pnl), func.count(Position.id))
            .where(Position.status == PositionStatus.closed)
            .group_by(Position.exchange)
        )
        for row in r.all():
            print(f'  {row[0]}: realized={row[1] or 0} count={row[2]}')
        
        # 3. Recent closed positions (last 24h) for real traders
        print()
        print('--- Recent 24h real closed positions ---')
        since = datetime.now(tz=timezone.utc) - timedelta(hours=24)
        r = await s.execute(
            select(Trader).where(Trader.name.in_(['实盘合约AI-OKX-BTC', '实盘合约AI-Binance-BTC']))
        )
        real_traders = {t.id: t.name for t in r.scalars().all()}
        
        r = await s.execute(
            select(Position).where(
                Position.trader_id.in_(real_traders.keys()),
                Position.status == PositionStatus.closed,
                Position.closed_at >= since,
            ).order_by(Position.closed_at.desc())
        )
        closed = r.scalars().all()
        total_real = Decimal('0')
        for p in closed:
            rp = p.realized_pnl or Decimal('0')
            total_real += rp
            print(f'  {real_traders.get(p.trader_id, "?")}: {p.symbol} {p.side} realized={rp} closed={p.closed_at}')
        print(f'  24h real total: {total_real}')
        
        # 4. Mark all real DB positions as closed (sync)
        print()
        print('=== SYNC DB: close all real trader positions ===')
        r = await s.execute(
            select(Position).where(
                Position.trader_id.in_(real_traders.keys()),
                Position.status == PositionStatus.open
            )
        )
        for p in r.scalars().all():
            print(f'  Closing DB: {p.symbol} {p.side} pnl={p.unrealized_pnl}')
            p.status = PositionStatus.closed
            p.closed_at = datetime.now(tz=timezone.utc)
            p.realized_pnl = p.unrealized_pnl
            p.unrealized_pnl = Decimal('0')
        await s.commit()
        
        # 5. Final balance check
        print()
        print('=== FINAL BALANCES ===')
        for name, exc in [('实盘合约AI-OKX-BTC', Exchange.okx), ('实盘合约AI-Binance-BTC', Exchange.binance)]:
            r = await s.execute(select(Trader).where(Trader.name == name))
            t = r.scalar_one_or_none()
            if not t: continue
            try:
                conn = await cm.get_connection(t.tenant_id, exc, is_testnet=False)
                try:
                    bal = await conn.adapter.get_balance(exc.value, TradeType.futures)
                    pos = await conn.adapter.get_positions(exc.value, TradeType.futures)
                    usdt = next((b for b in bal if b.asset == 'USDT'), None) if bal else None
                    if usdt:
                        print(f'  {name}: USDT free={usdt.free:.4f} used={usdt.used:.4f} total={usdt.total:.4f} | {len(pos) if pos else 0} pos')
                    else:
                        print(f'  {name}: no USDT balance')
                finally:
                    await conn.adapter.close()
            except Exception as e:
                print(f'  {name}: ERROR {str(e)[:200]}')

asyncio.run(main())