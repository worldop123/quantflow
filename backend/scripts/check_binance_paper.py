"""检查Binance模拟盘余额并尝试充值"""
import asyncio, sys
sys.path.insert(0, '/app')

from execution.connection_manager import get_connection_manager
from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select

async def main():
    cm = get_connection_manager()
    
    # Check Binance paper trader
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader).where(Trader.id == '69c87d34-8c96-463f-bf9b-2a94c76c0882'))
        t = r.scalar_one_or_none()
        if not t:
            print("Binance paper trader not found")
            return
        
        try:
            conn = await cm.get_connection(t.tenant_id, t.exchange, is_testnet=True)
            adapter = conn.adapter
            
            # Get balance
            bal = await adapter.get_balance(exchange='binance', trade_type='futures')
            print("=== Binance 模拟盘余额 ===")
            usdt_found = False
            for b in bal:
                if float(b.total) > 0:
                    print(f"  {b.asset}: free={float(b.free):.6f} used={float(b.used):.6f} total={float(b.total):.6f}")
                    if b.asset == 'USDT':
                        usdt_found = True
                        print(f"\n  USDT: free={float(b.free):.6f} total={float(b.total):.6f}")
            
            if not usdt_found:
                print("  USDT: 0.00 (余额为空!)")
                print("\n  Binance 测试网余额为0，无法交易。")
                print("  需要手动充值: https://testnet.binancefuture.com/en/futures/BTC_USDT")
                print("  或使用币安测试网水龙头: https://testnet.binance.vision/")
            
            # Check if there are any spot assets that could be transferred
            spot_bal = await adapter.get_balance(exchange='binance', trade_type='spot')
            print("\n=== Binance 模拟盘现货余额 ===")
            for b in spot_bal:
                if float(b.total) > 0:
                    print(f"  {b.asset}: free={float(b.free):.6f} total={float(b.total):.6f}")
            
            await adapter.close()
        except Exception as e:
            print(f"ERROR: {e}")

asyncio.run(main())