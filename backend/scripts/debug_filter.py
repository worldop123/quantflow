"""检查加密货币过滤器对特定 symbol 的判断。"""
import asyncio
from common.crypto_filter import is_crypto_symbol, get_crypto_bases, _KNOWN_NON_CRYPTO_BASES


async def check():
    cb = await get_crypto_bases()
    print(f"crypto_bases count: {len(cb)}")
    print(f"MOG in crypto_bases: {'MOG' in cb}")
    print(f"1000000MOG in crypto_bases: {'1000000MOG' in cb}")
    print(f"MOG in blacklist: {'MOG' in _KNOWN_NON_CRYPTO_BASES}")
    print(f"1000000MOG in blacklist: {'1000000MOG' in _KNOWN_NON_CRYPTO_BASES}")

    for sym in ["1000000MOG/USDT:USDT", "1000RATS/USDT:USDT", "1000BONK/USDT:USDT", "MOG/USDT:USDT"]:
        r = await is_crypto_symbol(sym)
        print(f"is_crypto_symbol({sym}) = {r}")

    # Check what bases start with M
    m_bases = sorted([b for b in cb if b.startswith("M")])
    print(f"\nBases starting with M: {m_bases[:20]}")


asyncio.run(check())
