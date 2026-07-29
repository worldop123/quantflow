"""检查测试网余额"""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from common.models import ApiKey, Exchange
from execution.connection_manager import get_connection_manager
from sqlalchemy import select
import logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("check_balance")

async def main():
    cm = get_connection_manager()
    async with AsyncSessionLocal() as session:
        # 查测试网 API Key
        for exc in [Exchange.binance, Exchange.okx]:
            result = await session.execute(
                select(ApiKey).where(
                    ApiKey.exchange == exc,
                    ApiKey.is_testnet == True,
                ).order_by(ApiKey.created_at.desc()).limit(1)
            )
            key = result.scalar_one_or_none()
            if not key:
                logger.warning("No testnet key for %s", exc.value)
                continue
            
            try:
                conn = await cm.get_connection(
                    tenant_id=key.tenant_id,
                    exchange=exc,
                    is_testnet=True,
                    api_key_id=key.id,
                )
                ccxt_ex = conn.adapter._ccxt
                balance = await ccxt_ex.fetch_balance()
                total_usdt = balance.get("USDT", {}).get("total", 0) or balance.get("total", {}).get("USDT", 0)
                free_usdt = balance.get("USDT", {}).get("free", 0) or balance.get("free", {}).get("USDT", 0)
                logger.info("%s testnet: total=%s free=%s", exc.value, total_usdt, free_usdt)
                # 打印所有非零余额
                for coin, info in balance.get("total", {}).items():
                    if info and float(info) > 0:
                        free_info = balance.get("free", {}).get(coin, 0)
                        logger.info("  %s: total=%s free=%s", coin, info, free_info)
            except Exception as e:
                logger.error("%s testnet balance fetch failed: %s", exc.value, str(e)[:200])

asyncio.run(main())