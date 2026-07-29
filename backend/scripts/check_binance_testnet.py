"""检查 Binance 测试网余额 + 尝试充值"""
import asyncio, sys, uuid
sys.path.insert(0, '/app')

from common.models import Exchange
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import TradeType

async def main():
    tenant_id = uuid.UUID('288d9d30-affb-48e9-9763-348fe83d40bb')
    cm = get_connection_manager()
    
    # Binance testnet
    conn = await cm.get_connection(tenant_id, Exchange.binance, True)
    
    # Get full balance
    try:
        balances = await conn.adapter.get_balance('binance', TradeType.futures)
        print('=== Binance Testnet Balance ===')
        non_zero = [b for b in balances if float(b.total or 0) > 0]
        if non_zero:
            for b in non_zero:
                print(f'  {b.asset}: free={b.free} used={b.used} total={b.total}')
        else:
            print('  ALL BALANCES ARE ZERO')
            # Show first few for verification
            for b in balances[:5]:
                print(f'  {b.asset}: free={b.free} total={b.total}')
    except Exception as e:
        print(f'  Balance error: {e}')
    
    # Try to get positions
    positions = await conn.adapter.get_positions('binance', TradeType.futures)
    print(f'')
    print(f'  Positions: {len(positions)}')
    
    # Check if there's a way to get testnet funds
    # Binance testnet sometimes has a faucet or the account resets monthly
    print(f'')
    print('=== Binance Testnet Faucet Info ===')
    print('  URL: https://testnet.binancefuture.com/')
    print('  Manual: Go to the URL, connect wallet, request testnet funds')
    print('  Monthly reset: Binance testnet resets on the 1st of each month')

asyncio.run(main())