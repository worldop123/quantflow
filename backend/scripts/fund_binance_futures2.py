"""Binance测试网: 尝试通过fapi给合约钱包充值"""
import asyncio, sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from common.models import ApiKey, Exchange
from sqlalchemy import select
from execution.connection_manager import get_connection_manager

async def main():
    cm = get_connection_manager()
    
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(ApiKey).where(
                ApiKey.exchange == Exchange.binance,
                ApiKey.is_testnet == True,
            ).order_by(ApiKey.created_at.desc()).limit(1)
        )
        key = r.scalar_one_or_none()
        if not key:
            print("无Binance测试网API Key")
            return
        
        conn = await cm.get_connection(
            tenant_id=key.tenant_id,
            exchange=Exchange.binance,
            is_testnet=True,
            api_key_id=key.id,
        )
        ccxt_ex = conn.adapter._ccxt
        
        # 列出所有fapi方法
        all_fapi = sorted([m for m in dir(ccxt_ex) if 'fapi' in m.lower()])
        print("所有fapi方法:")
        for m in all_fapi:
            print(f"  {m}")
        
        # 尝试找transfer/deposit/fund相关
        fund_methods = [m for m in all_fapi if any(k in m.lower() for k in ['transfer', 'deposit', 'fund', 'balance', 'account', 'income', 'wallet'])]
        print(f"\n资金相关方法: {fund_methods}")
        
        # 尝试fapiPrivateGetIncome
        print("\n=== fapiPrivateGetIncome ===")
        try:
            result = await ccxt_ex.fapiPrivateGetIncome({"limit": 5})
            print(json.dumps(result, indent=2)[:500])
        except Exception as e:
            print(f"Failed: {e}")
        
        await ccxt_ex.close()

asyncio.run(main())