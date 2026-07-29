"""Check Binance testnet balance directly."""
import asyncio
import sys
sys.path.insert(0, '/app')

from common.ccxt_proxy import apply_proxy
import ccxt.async_support as ccxt


async def check():
    e = ccxt.binance({"options": {"defaultType": "future"}})
    e.set_sandbox_mode(True)
    apply_proxy(e)
    try:
        b = await e.fetch_balance()
        usdt = b.get("USDT", {})
        print(f"Binance Testnet USDT: free={usdt.get('free', 0)} total={usdt.get('total', 0)}")
        # Check all non-zero balances
        for asset, info in b.get("total", {}).items():
            if isinstance(info, dict):
                val = info.get("total", info) if isinstance(info, dict) else info
            else:
                val = info
            if val and float(val) > 0:
                print(f"  {asset}: {val}")
        # Check positions
        pos = await e.fetch_positions()
        active = [p for p in pos if float(p.get("contracts", 0) or 0) > 0]
        print(f"Positions: {len(active)}")
        for p in active:
            pnl = float(p.get("unrealizedPnl", 0) or 0)
            print(f"  {p['symbol']} {p['side']} amt={p['contracts']} pnl={pnl:.4f}")
    finally:
        await e.close()


asyncio.run(check())