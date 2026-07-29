"""检查OKX实盘保证金详情并修复"""
import asyncio, sys
sys.path.insert(0, '/app')

from execution.connection_manager import get_connection_manager
from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select
from datetime import datetime, timezone

async def main():
    cm = get_connection_manager()
    
    # Check OKX real trader
    async with AsyncSessionLocal() as s:
        r = await s.execute(select(Trader).where(Trader.id == 'e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172'))
        t = r.scalar_one_or_none()
        if not t:
            print("OKX real trader not found")
            return
        
        try:
            conn = await cm.get_connection(t.tenant_id, t.exchange, is_testnet=False)
            adapter = conn.adapter
            
            # Get balance
            bal = await adapter.get_balance(exchange='okx', trade_type='futures')
            print("=== OKX 实盘余额 ===")
            for b in bal:
                if float(b.total) > 0:
                    print(f"  {b.asset}: free={b.free:.6f} used={b.used:.6f} total={b.total:.6f}")
            
            usdt_bal = next((b for b in bal if b.asset == 'USDT'), None)
            if usdt_bal:
                free_usdt = float(usdt_bal.free)
                print(f"\n  USDT free: {free_usdt:.6f}")
                
                # Calculate safe position size
                # OKX needs initial margin + maintenance margin
                # With 10x leverage, initial margin = 10% of position value
                # Safe: use 50% of free as margin, position = margin * leverage
                safe_margin = free_usdt * 0.6  # 60% of free as margin
                position_value = safe_margin * 10  # 10x leverage
                print(f"  Safe margin (60%): {safe_margin:.4f} USDT")
                print(f"  Max position value: {position_value:.4f} USDT")
                
                # Update config
                cfg = dict(t.config or {})
                cfg['position_size_pct'] = 0.60  # 60% (was 85%)
                cfg['max_concurrent_positions'] = 1
                cfg['leverage'] = 10
                cfg['strategy_params'] = cfg.get('strategy_params', {})
                cfg['strategy_params']['position_size_pct'] = 0.60
                cfg['strategy_params']['leverage'] = 10
                t.config = cfg
                t.updated_at = datetime.now(tz=timezone.utc)
                await s.commit()
                print(f"\n  已更新: position_size_pct = 0.60 (margin={free_usdt * 0.6:.4f} USDT, pos_value={free_usdt * 0.6 * 10:.4f} USDT)")
            
            await adapter.close()
        except Exception as e:
            print(f"ERROR: {e}")

asyncio.run(main())