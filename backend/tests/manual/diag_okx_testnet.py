"""测试 OKX testnet 真实 fetch_balance/fetch_positions 调用,看具体错误。"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid

# 必须放在 ccxt 导入前清除代理
os.environ.pop("HTTPS_PROXY", None)
os.environ.pop("HTTP_PROXY", None)
os.environ.pop("https_proxy", None)
os.environ.pop("http_proxy", None)
os.environ.pop("ALL_PROXY", None)
os.environ.pop("all_proxy", None)

import ccxt.async_support as ccxt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


async def test_direct() -> None:
    """直接 ccxt 调用,排除代理 + 清楚看清错误。"""
    print("\n" + "=" * 70)
    print("Direct ccxt OKX testnet fetch_balance (no proxy)")
    print("=" * 70)

    inst = ccxt.okx({
        "apiKey": "dummy",
        "secret": "dummy",
        "enableRateLimit": True,
        "timeout": 10000,
        "options": {},
        "aiohttp_trust_env": False,
    })
    inst.set_sandbox_mode(True)
    inst.headers["x-simulated-trading"] = "1"

    print(f"  hostname = {inst.hostname}")
    print(f"  x-simulated-trading header = {inst.headers.get('x-simulated-trading')}")

    try:
        await inst.load_markets()
        print(f"  load_markets OK, markets = {len(inst.markets)}")
        # 现在 spot 默认
        inst.options["defaultType"] = "spot"
        print("\n  fetch_balance (spot)...")
        bal = await inst.fetch_balance()
        print(f"  OK, total = {list(bal.get('total', {}).keys())[:5]}")
    except Exception as e:
        print(f"  FAIL: {type(e).__name__}: {str(e)[:500]}")
    finally:
        await inst.close()


async def test_via_cm() -> None:
    """通过 ConnectionManager 调用,看代理 + 真实 key 是否工作。"""
    print("\n" + "=" * 70)
    print("ConnectionManager.get_connection OKX testnet (with real key + proxy)")
    print("=" * 70)

    from common.config import settings
    print(f"  settings.exchange_https_proxy = {repr(getattr(settings, 'exchange_https_proxy', None))}")

    from execution.connection_manager import get_connection_manager
    from common.models import Exchange
    from execution.exchange_adapter import TradeType

    cm = get_connection_manager()
    tenant_id = uuid.UUID("e2231d76-295e-4425-86a4-fd538b429ff4")

    try:
        conn = await cm.get_connection(tenant_id, Exchange("okx"), True)
        inst = conn.adapter._ccxt  # type: ignore[attr-defined]
        print(f"  conn.is_testnet = {conn.is_testnet}")
        print(f"  inst.hostname = {inst.hostname}")
        print(f"  x-simulated-trading = {inst.headers.get('x-simulated-trading')}")

        print("\n  get_balance(spot)...")
        try:
            balances = await conn.adapter.get_balance("okx", TradeType.spot)
            print(f"  OK, balances = {len(balances)}")
            for b in balances[:5]:
                print(f"    {b.asset}: free={b.free} total={b.total}")
        except Exception as e:
            print(f"  FAIL: {type(e).__name__}: {str(e)[:500]}")

        print("\n  get_positions(futures)...")
        try:
            positions = await conn.adapter.get_positions("okx", TradeType.futures)
            print(f"  OK, positions = {len(positions)}")
            for p in positions[:5]:
                print(f"    {p.symbol}: side={p.side} amount={p.amount}")
        except Exception as e:
            print(f"  FAIL: {type(e).__name__}: {str(e)[:500]}")
    finally:
        await cm.close_all()


async def main() -> None:
    await test_direct()
    await test_via_cm()


if __name__ == "__main__":
    asyncio.run(main())
