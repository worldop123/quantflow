"""检查测试网余额和保证金"""
import asyncio, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from common.models import ApiKey, Exchange
from sqlalchemy import select
from execution.connection_manager import get_connection_manager

async def main():
    cm = get_connection_manager()
    
    async with AsyncSessionLocal() as s:
        for exc in [Exchange.binance, Exchange.okx]:
            r = await s.execute(
                select(ApiKey).where(
                    ApiKey.exchange == exc,
                    ApiKey.is_testnet == True,
                ).order_by(ApiKey.created_at.desc()).limit(1)
            )
            key = r.scalar_one_or_none()
            if not key:
                print(f"{exc.value}: 无测试网 API Key")
                continue
            
            print(f"\n{'='*50}")
            print(f"{exc.value} testnet | key_id={key.id} | label={key.label}")
            
            try:
                conn = await cm.get_connection(
                    tenant_id=key.tenant_id,
                    exchange=exc,
                    is_testnet=True,
                    api_key_id=key.id,
                )
                ccxt_ex = conn.adapter._ccxt
                
                # 余额
                balance = await ccxt_ex.fetch_balance()
                total_usdt = balance.get("USDT", {}).get("total", 0) or balance.get("total", {}).get("USDT", 0)
                free_usdt = balance.get("USDT", {}).get("free", 0) or balance.get("free", {}).get("USDT", 0)
                used_usdt = balance.get("USDT", {}).get("used", 0) or balance.get("used", {}).get("USDT", 0)
                print(f"  USDT: total={total_usdt} free={free_usdt} used={used_usdt}")
                
                # 所有非零余额
                print(f"  非零余额:")
                has_any = False
                for coin, info in balance.get("total", {}).items():
                    if info and float(info) > 0:
                        free_info = balance.get("free", {}).get(coin, 0)
                        used_info = balance.get("used", {}).get(coin, 0)
                        print(f"    {coin}: total={info} free={free_info} used={used_info}")
                        has_any = True
                if not has_any:
                    print(f"    (全部为零)")
                
                # 持仓
                try:
                    positions = await ccxt_ex.fetch_positions()
                    open_pos = [p for p in positions if float(p.get('contracts', 0)) > 0]
                    print(f"  持仓数: {len(open_pos)}")
                    for p in open_pos:
                        print(f"    {p.get('symbol')} | {p.get('side')} | contracts={p.get('contracts')} | pnl={p.get('unrealizedPnl')}")
                except Exception as e:
                    print(f"  持仓查询失败: {e}")
                
                # 市场信息（BTC）
                try:
                    market = await ccxt_ex.fetch_market("BTC/USDT:USDT")
                    print(f"  BTC/USDT:USDT: min_amount={market.get('limits', {}).get('amount', {}).get('min')} "
                          f"min_cost={market.get('limits', {}).get('cost', {}).get('min')} "
                          f"contract_size={market.get('contractSize')}")
                except Exception as e:
                    print(f"  BTC market info failed: {e}")
                    
            except Exception as e:
                print(f"  连接失败: {e}")

asyncio.run(main())