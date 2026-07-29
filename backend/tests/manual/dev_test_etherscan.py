"""完全复制 _fetch_whale_via_etherscan 逻辑,加详细日志。"""
import asyncio
import httpx
from common.config import settings
from common.onchain import (
    _ERC20_CONTRACTS_ETH,
    _TRANSFER_EVENT_TOPIC,
    _ETHERSCAN_TIMEOUT,
    _ETHERSCAN_API_URL,
    _ETHERSCAN_BLOCK_LOOKBACK,
)


async def t() -> None:
    api_key = (settings.etherscan_api_key or "").strip()
    print(f"api_key: {api_key[:10]}...")

    await asyncio.sleep(1.0)  # 限流保护

    sym = "USDT"
    info = _ERC20_CONTRACTS_ETH[sym]
    print(f"contract: {info['address']} decimals={info['decimals']}")

    async with httpx.AsyncClient(
        timeout=_ETHERSCAN_TIMEOUT,
        headers={"User-Agent": "curl/8.5.0", "Accept": "application/json"},
    ) as client:
        # Step 1: blockNumber
        r = await client.get(
            _ETHERSCAN_API_URL,
            params={
                "chainid": "1",
                "module": "proxy",
                "action": "eth_blockNumber",
                "apikey": api_key,
            },
        )
        print(f"blockNumber status_code: {r.status_code}")
        print(f"blockNumber text: {r.text[:200]}")
        block_data = r.json()
        latest_block_hex = block_data.get("result", "0x0")
        latest_block = int(latest_block_hex, 16)
        print(f"latest_block: {latest_block}")

        from_block = max(0, latest_block - _ETHERSCAN_BLOCK_LOOKBACK)
        print(f"from_block: {from_block} (lookback={_ETHERSCAN_BLOCK_LOOKBACK})")

        # Step 2: getLogs
        params = {
            "chainid": "1",
            "module": "logs",
            "action": "getLogs",
            "fromBlock": str(from_block),
            "toBlock": str(latest_block),
            "address": info["address"],
            "topic0": _TRANSFER_EVENT_TOPIC,
            "apikey": api_key,
            "page": "1",
            "offset": "1000",
        }
        resp = await client.get(_ETHERSCAN_API_URL, params=params)
        print(f"getLogs status_code: {resp.status_code}")
        print(f"getLogs text (first 300): {resp.text[:300]}")
        data = resp.json()
        print(f"status: {data.get('status')}")
        print(f"message: {data.get('message')}")
        result = data.get("result")
        print(f"result type: {type(result).__name__}")
        if isinstance(result, list):
            print(f"result count: {len(result)}")
            if result:
                print(f"first log keys: {list(result[0].keys())}")
                print(f"first log data: {result[0].get('data', 'N/A')[:50]}")


if __name__ == "__main__":
    asyncio.run(t())
