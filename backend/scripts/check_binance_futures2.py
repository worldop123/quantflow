"""Binance测试网合约余额检查v2"""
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
        
        # 尝试多种方式查合约余额
        methods = [
            ("fapiPrivateV2GetAccount", lambda: ccxt_ex.fapiPrivateV2GetAccount()),
            ("fapiPrivateV2GetBalance", lambda: ccxt_ex.fapiPrivateV2GetBalance()),
            ("fapiPrivateGetAccount", lambda: ccxt_ex.fapiPrivateGetAccount()),
            ("fetch_balance(type=future)", lambda: ccxt_ex.fetch_balance({"type": "future"})),
            ("fetch_balance(type=swap)", lambda: ccxt_ex.fetch_balance({"type": "swap"})),
        ]
        
        for name, fn in methods:
            try:
                result = await fn()
                print(f"\n=== {name} 成功 ===")
                print(f"  raw type={type(result).__name__}, len={len(result) if hasattr(result, '__len__') else 'N/A'}")
                print(f"  full result: {json.dumps(result, indent=2, default=str)[:2000]}")
                if isinstance(result, dict):
                    # 提取关键信息
                    if "assets" in result:
                        for a in result["assets"]:
                            bal = float(a.get("walletBalance", 0) or a.get("balance", 0))
                            if bal > 0:
                                print(f"  {a.get('asset','?')}: walletBalance={a.get('walletBalance')} available={a.get('availableBalance')} marginBalance={a.get('marginBalance')}")
                    elif "total" in result:
                        for coin, info in result.get("total", {}).items():
                            if float(info) > 0:
                                print(f"  {coin}: total={info} free={result.get('free',{}).get(coin)}")
                    elif "info" in result:
                        print(json.dumps(result["info"], indent=2)[:500])
                    else:
                        # 可能是余额数组
                        if isinstance(result, list):
                            for item in result:
                                if float(item.get("balance", 0)) > 0:
                                    print(f"  {item.get('asset','?')}: balance={item.get('balance')} available={item.get('availableBalance')}")
                        else:
                            print(json.dumps(result, indent=2)[:500])
                else:
                    print(f"  结果: {result}")
                break  # 成功后退出
            except Exception as e:
                print(f"  {name} 失败: {str(e)[:150]}")
        
        await ccxt_ex.close()

asyncio.run(main())