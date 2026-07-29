"""Binance测试网: 尝试给合约钱包充值"""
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
        
        # 尝试1: POST /sapi/v1/asset/transfer (Universal Transfer)
        print("=== 尝试: sapiV1PostAssetTransfer ===")
        try:
            result = await ccxt_ex.sapiPostAssetTransfer({
                "type": "MAIN_UMFUTURE",
                "asset": "USDT",
                "amount": 2000,
            })
            print(f"Success: {json.dumps(result, indent=2)}")
        except Exception as e:
            print(f"Failed: {e}")
        
        # 尝试2: POST /sapi/v1/futures/transfer
        print("\n=== 尝试: sapiPostFuturesTransfer ===")
        try:
            result = await ccxt_ex.sapiPostFuturesTransfer({
                "asset": "USDT",
                "amount": 2000,
                "type": 1,
            })
            print(f"Success: {json.dumps(result, indent=2)}")
        except Exception as e:
            print(f"Failed: {e}")
        
        # 尝试3: 直接调用 fapi private transfer
        print("\n=== 尝试: fapiPrivatePostTransfer (funding) ===")
        try:
            # Try the funding wallet endpoint
            result = await ccxt_ex.sapiPostAssetGetFundingAsset({
                "asset": "USDT",
            })
            print(f"Funding wallet: {json.dumps(result, indent=2)}")
        except Exception as e:
            print(f"Failed: {e}")
        
        # 尝试4: 看看有没有其他API可以转账
        print("\n=== 尝试: 查看可用的sapi方法 ===")
        sapi_methods = [m for m in dir(ccxt_ex) if m.startswith('sapi')]
        print(f"可用sapi方法: {sapi_methods}")
        
        fapi_methods = [m for m in dir(ccxt_ex) if m.startswith('fapiPrivate')]
        print(f"可用fapiPrivate方法: {fapi_methods}")
        
        await ccxt_ex.close()

asyncio.run(main())