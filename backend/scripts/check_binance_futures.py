"""Binance测试网合约余额检查 + 尝试划转"""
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
        
        print(f"URLs: {json.dumps(ccxt_ex.urls, indent=2)}")
        print(f"options: {json.dumps({k:v for k,v in ccxt_ex.options.items() if 'default' in k or 'type' in k or 'fetch' in k}, indent=2)}")
        
        # 尝试直接用fapi查余额
        print("\n--- fapiPrivateGetBalance ---")
        try:
            bal = await ccxt_ex.fapiPrivateGetBalance()
            print(json.dumps(bal, indent=2))
            for asset in bal:
                if float(asset.get('balance', 0)) > 0:
                    print(f"  {asset['asset']}: balance={asset['balance']} available={asset.get('availableBalance', '?')}")
        except Exception as e:
            print(f"fapiPrivateGetBalance失败: {e}")
        
        # 尝试用fapiPrivatePostTransfer
        print("\n--- fapiPrivatePostTransfer (spot->futures) ---")
        try:
            # Universal Transfer API
            result = await ccxt_ex.fapiPrivatePostTransfer({
                "asset": "USDT",
                "amount": 2000,
                "type": "MAIN_UMFUTURE"  # MAIN -> USD-M Futures
            })
            print(f"Transfer result: {result}")
        except Exception as e:
            print(f"Transfer失败: {e}")
        
        # 另一种方式: POST /sapi/v1/futures/transfer
        print("\n--- sapiPrivatePostFuturesTransfer ---")
        try:
            result = await ccxt_ex.sapiPrivatePostFuturesTransfer({
                "asset": "USDT",
                "amount": 2000,
                "type": 1
            })
            print(f"Transfer result: {result}")
        except Exception as e:
            print(f"Transfer失败: {e}")
        
        await ccxt_ex.close()

asyncio.run(main())