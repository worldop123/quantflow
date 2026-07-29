"""立即触发一次 OnChainPoller 拉取,把 Etherscan 拿到的 ERC20 鲸鱼转账写入 DB。

不等待 OnChainPoller 下一轮 5 分钟周期;直接调 _fetch_and_persist_symbol_chain,
把 USDT/USDC/WBTC/DAI 大额转账入库,然后通过查 DB 验证前端可见。
"""
import asyncio
from market_data.onchain_poller import _fetch_and_persist_symbol_chain


async def t() -> None:
    # 触发以太坊主网 ERC20 鲸鱼转账拉取(修复后的 topic0 现在能拿到数据)
    targets = [
        ("USDT", "ethereum"),
        ("USDC", "ethereum"),
        ("BTC", "ethereum"),   # BTC -> WBTC
        ("DAI", "ethereum"),
    ]
    for sym, chain in targets:
        print(f"--- 拉取 {sym}/{chain} ---")
        try:
            r = await _fetch_and_persist_symbol_chain(sym, chain)
            print(f"  count_metrics={r['count_metrics']}  count_whales={r['count_whales']}")
        except Exception as exc:
            print(f"  失败: {exc}")
        # Etherscan 限流保护:每次调用间隔 1.5s(免费层 3/sec)
        await asyncio.sleep(1.5)


if __name__ == "__main__":
    asyncio.run(t())
