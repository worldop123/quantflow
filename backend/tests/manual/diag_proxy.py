"""诊断后端 ConnectionManager 代理注入是否导致 testnet 持仓拉取失败。"""
import asyncio
from common.config import settings
from common.ccxt_proxy import apply_proxy
from execution.connection_manager import get_connection_manager
from common.models import Exchange
import uuid


async def main():
    print(f"settings.exchange_https_proxy = {repr(getattr(settings, 'exchange_https_proxy', '<missing>'))}")
    print(f"settings.exchange_http_proxy  = {repr(getattr(settings, 'exchange_http_proxy', '<missing>'))}")

    # 测试 apply_proxy 注入(2026-07-26 STAB:apply_proxy 已改为 async)
    cfg = {"options": {}}
    cfg = await apply_proxy(cfg)
    print(f"apply_proxy result: aiohttp_proxy={cfg.get('aiohttp_proxy', '<none>')}")
    print(f"apply_proxy result: proxies={cfg.get('proxies', '<none>')}")

    # 用真实 ConnectionManager 拉 OKX testnet 持仓
    cm = get_connection_manager()
    tenant_id = uuid.UUID("8dedba3a-a764-4017-ae88-8c64d963d23c")
    print("\n=== ConnectionManager.get_connection(okx, testnet) ===")
    try:
        conn = await cm.get_connection(tenant_id, Exchange("okx"), True)
        from execution.exchange_adapter import TradeType
        print("  got connection, fetching positions...")
        positions = await conn.adapter.get_positions("okx", TradeType.futures)
        print(f"  OK! positions={len(positions)}")
    except Exception as e:
        print(f"  FAIL: {type(e).__name__}: {e}")


if __name__ == "__main__":
    asyncio.run(main())
