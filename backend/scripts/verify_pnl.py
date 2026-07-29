"""验证交易所实际PnL和监控状态"""
import asyncio, sys, uuid
sys.path.insert(0, '/app')

from common.models import Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType

async def main():
    tenant_id = uuid.UUID('288d9d30-affb-48e9-9763-348fe83d40bb')
    cm = get_connection_manager()
    
    # OKX testnet positions
    conn = await cm.get_connection(tenant_id, Exchange.okx, True)
    positions = await conn.adapter.get_positions('okx', TradeType.futures)
    print('=== OKX Testnet Exchange Positions ===')
    total_pnl = 0.0
    for p in positions:
        pnl = p.unrealized_pnl or 0.0
        total_pnl += pnl
        print(f'  {p.symbol} side={p.side} amt={p.amount} entry={p.entry_price} '
              f'mark={p.mark_price} pnl={pnl} margin={p.margin}')
    print(f'  Total PnL: {total_pnl:.2f} USDT')
    
    # OKX testnet balance
    try:
        balances = await conn.adapter.get_balance('okx', TradeType.futures)
        usdt_bal = [b for b in balances if b.asset == 'USDT']
        if usdt_bal:
            b = usdt_bal[0]
            print(f'')
            print(f'  Balance: USDT free={b.free} used={b.used} total={b.total}')
    except Exception as e:
        print(f'  Balance error: {e}')
    
    # OKX real positions
    print(f'')
    conn2 = await cm.get_connection(tenant_id, Exchange.okx, False)
    positions2 = await conn2.adapter.get_positions('okx', TradeType.futures)
    print(f'=== OKX Real Exchange Positions ({len(positions2)}) ===')
    for p in positions2:
        print(f'  {p.symbol} side={p.side} amt={p.amount} entry={p.entry_price} '
              f'mark={p.mark_price} pnl={p.unrealized_pnl}')
    
    try:
        balances2 = await conn2.adapter.get_balance('okx', TradeType.futures)
        usdt_bal2 = [b for b in balances2 if b.asset == 'USDT']
        if usdt_bal2:
            b = usdt_bal2[0]
            print(f'  Balance: USDT free={b.free} used={b.used} total={b.total}')
    except Exception as e:
        print(f'  Balance error: {e}')
    
    # Binance real
    print(f'')
    conn3 = await cm.get_connection(tenant_id, Exchange.binance, False)
    positions3 = await conn3.adapter.get_positions('binance', TradeType.futures)
    print(f'=== Binance Real Exchange Positions ({len(positions3)}) ===')
    for p in positions3:
        print(f'  {p.symbol} side={p.side} amt={p.amount} entry={p.entry_price} '
              f'mark={p.mark_price} pnl={p.unrealized_pnl}')
    
    try:
        balances3 = await conn3.adapter.get_balance('binance', TradeType.futures)
        usdt_bal3 = [b for b in balances3 if b.asset == 'USDT']
        if usdt_bal3:
            b = usdt_bal3[0]
            print(f'  Balance: USDT free={b.free} used={b.used} total={b.total}')
    except Exception as e:
        print(f'  Balance error: {e}')

asyncio.run(main())