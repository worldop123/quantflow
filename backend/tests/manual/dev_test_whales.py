"""验证修复后 get_whale_transfers 完整链路:Etherscan 拉取 → 阈值过滤 → 返回鲸鱼转账。

修复内容(2026-07-26):
  _TRANSFER_EVENT_TOPIC 末位 4ef → 3ef(原常量错 1 字符,导致 Etherscan 永远返回 No records found)
"""
import asyncio
from common.onchain import get_whale_transfers, _TRANSFER_EVENT_TOPIC


async def t() -> None:
    print(f"使用的 topic0: {_TRANSFER_EVENT_TOPIC}")
    print(f"长度: {len(_TRANSFER_EVENT_TOPIC)} chars (应该 66)")
    print()

    # USDT
    whales = await get_whale_transfers("USDT", threshold_usd=1_000_000, limit=10)
    print(f"USDT 大额转账 (>=1M USD): {len(whales)} 条")
    for w in whales[:5]:
        v = w.get("value_usd", 0)
        frm = (w.get("from") or "")[:10]
        to = (w.get("to") or "")[:10]
        blk = w.get("block_number")
        print(f"  value=${v:,.0f}  from={frm}...  to={to}...  block={blk}")

    # WBTC(BTC symbol 映射到 WBTC 合约)
    whales_btc = await get_whale_transfers("BTC", threshold_usd=1_000_000, limit=10)
    print(f"\nWBTC 大额转账 (>=1M USD): {len(whales_btc)} 条")
    for w in whales_btc[:3]:
        v = w.get("value_usd", 0)
        blk = w.get("block_number")
        print(f"  value=${v:,.0f}  block={blk}")

    # USDC
    whales_usdc = await get_whale_transfers("USDC", threshold_usd=1_000_000, limit=10)
    print(f"\nUSDC 大额转账 (>=1M USD): {len(whales_usdc)} 条")

    # DAI
    whales_dai = await get_whale_transfers("DAI", threshold_usd=1_000_000, limit=10)
    print(f"\nDAI 大额转账 (>=1M USD): {len(whales_dai)} 条")


if __name__ == "__main__":
    asyncio.run(t())
