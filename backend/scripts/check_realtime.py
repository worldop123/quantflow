"""检查实时状态"""
import asyncio, sys, uuid
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader, Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType
from sqlalchemy import select

async def main():
    # 1. DB positions
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id, isouter=True)
            .where(Position.status == PositionStatus.open)
        )
        rows = r.all()
        print(f'=== DB Open Positions ({len(rows)}) ===')
        for pos, trader in rows:
            tname = trader.name if trader else 'N/A'
            cfg = trader.config if trader else {}
            is_testnet = cfg.get('is_testnet', '?')
            print(f'  [{pos.exchange.value}] {pos.symbol} side={pos.side} amt={pos.amount} '
                  f'entry={pos.entry_price} sl={pos.stop_loss_price} tp={pos.take_profit_price} '
                  f'pnl={pos.unrealized_pnl} testnet={is_testnet}')
    
    # 2. Exchange positions + balances
    tenant_id = uuid.UUID('288d9d30-affb-48e9-9763-348fe83d40bb')
    cm = get_connection_manager()
    
    for ex in [Exchange.okx, Exchange.binance]:
        for is_testnet in [True, False]:
            try:
                conn = await cm.get_connection(tenant_id, ex, is_testnet)
                
                # Positions
                positions = await conn.adapter.get_positions(ex.value, TradeType.futures)
                print(f'')
                print(f'=== {ex.value} testnet={is_testnet} Exchange Positions ({len(positions)}) ===')
                for p in positions:
                    print(f'  {p.symbol} side={p.side} amt={p.amount} entry={p.entry_price} '
                          f'mark={p.mark_price} pnl={p.unrealized_pnl}')
                
                # Balance
                try:
                    balances = await conn.adapter.get_balance(ex.value, TradeType.futures)
                    usdt_bal = [b for b in balances if b.asset == 'USDT']
                    if usdt_bal:
                        b = usdt_bal[0]
                        print(f'  Balance: USDT free={b.free} used={b.used} total={b.total}')
                    else:
                        print(f'  Balance: No USDT balance found')
                        for b in balances[:5]:
                            print(f'    {b.asset}: free={b.free} total={b.total}')
                except Exception as e:
                    print(f'  Balance error: {e}')
            except Exception as e:
                print(f'')
                print(f'=== {ex.value} testnet={is_testnet} ===')
                print(f'  Error: {e}')

asyncio.run(main())