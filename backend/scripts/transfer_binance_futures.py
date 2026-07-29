"""Binance测试网: 划转USDT从现货到合约钱包"""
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
        
        # 检查现货余额
        balance = await ccxt_ex.fetch_balance()
        spot_usdt = float(balance.get("USDT", {}).get("free", 0))
        print(f"现货 USDT: {spot_usdt}")
        
        # 检查合约余额
        try:
            # 使用futures接口查余额
            futures_balance = await ccxt_ex.fetch_balance({"type": "future"})
            futures_usdt = float(futures_balance.get("USDT", {}).get("free", 0))
            print(f"合约 USDT: {futures_usdt}")
        except Exception as e:
            print(f"查合约余额失败: {e}")
            futures_usdt = 0
        
        # 划转 2000 USDT 到合约钱包
        if spot_usdt >= 2000:
            amount = 2000.0
            print(f"准备划转 {amount} USDT 从现货到合约...")
            try:
                # Binance futures transfer: spot -> futures
                result = await ccxt_ex.sapi_post_futures_transfer({
                    "asset": "USDT",
                    "amount": amount,
                    "type": 1  # 1 = spot to futures
                })
                print(f"划转结果: {result}")
            except Exception as e:
                print(f"划转失败: {e}")
                # 尝试ccxt内置方法
                try:
                    # ccxt unified method
                    result = await ccxt_ex.transfer("USDT", amount, "spot", "future")
                    print(f"transfer结果: {result}")
                except Exception as e2:
                    print(f"ccxt transfer也失败: {e2}")
        else:
            print(f"现货USDT不足({spot_usdt}), 跳过划转")
        
        # 关闭连接
        await ccxt_ex.close()

asyncio.run(main())