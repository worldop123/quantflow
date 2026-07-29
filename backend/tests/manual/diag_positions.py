"""诊断 testnet 持仓拉取失败的根因。临时脚本,用完即删。"""
import asyncio
import traceback
import ccxt.async_support as ccxt


async def test_exchange(exchange_id: str, key: str, secret: str, passphrase: str | None, is_testnet: bool):
    print(f"\n{'='*60}")
    print(f"测试 {exchange_id} testnet={is_testnet}")
    config = {
        "apiKey": key,
        "secret": secret,
        "enableRateLimit": True,
        "timeout": 15000,
        "options": {},
    }
    if passphrase:
        config["password"] = passphrase

    inst = getattr(ccxt, exchange_id)(config)

    # 启用 testnet(与 connection_manager._enable_testnet 一致)
    if is_testnet:
        if exchange_id == "binance":
            inst.enable_demo_trading(True)
            print(f"  binance demo_trading enabled, urls={inst.urls}")
        elif exchange_id == "okx":
            inst.set_sandbox_mode(True)
            inst.headers["x-simulated-trading"] = "1"
            print(f"  okx sandbox enabled")
        else:
            inst.set_sandbox_mode(True)
            print(f"  {exchange_id} sandbox enabled")

    try:
        # 1. load_markets
        print(f"  [1] load_markets(default)...")
        try:
            await inst.load_markets()
            print(f"      OK, markets={len(inst.markets)}")
        except Exception as e:
            print(f"      FAIL: {type(e).__name__}: {e}")

        # 2. fetch_balance (spot default)
        print(f"  [2] fetch_balance(default)...")
        try:
            bal = await inst.fetch_balance()
            print(f"      OK, total keys={list(bal.get('total', {}).keys())[:5]}")
        except Exception as e:
            print(f"      FAIL: {type(e).__name__}: {e}")

        # 3. set defaultType=swap + fetch_positions
        print(f"  [3] fetch_positions(swap)...")
        inst.options["defaultType"] = "swap"
        try:
            # 重新 load_markets with swap
            if inst.markets:
                inst.markets = None  # 强制重新加载
            positions = await inst.fetch_positions()
            print(f"      OK, positions={len(positions)}")
        except Exception as e:
            print(f"      FAIL: {type(e).__name__}: {e}")
            print(f"      traceback: {traceback.format_exc()[-500:]}")

    finally:
        await inst.close()


async def main():
    # OKX Demo
    await test_exchange(
        "okx",
        "eee092ea-df79-40bb-a345-4ab0777cc653",
        "7F79EF9F40F1222E537173389ED9684E",
        "1583429315Aa.",
        True,
    )
    # Binance Testnet
    await test_exchange(
        "binance",
        "yLhrb2sFF735kb6WTrwaMo2EKTF1TYUXpfhY8JuzvfmcMmlXsr69xs8RJpCSn1VO",
        "fvYqJiop2BJVxzfTzMSrW4KugYSIuZ81x1dNFa2kFutXgNaCNGt1aqHQXnNor4UA",
        None,
        True,
    )
    # Bybit Testnet
    await test_exchange(
        "bybit",
        "vGlcHCupZJv6nr5m3a",
        "AD3xEJsKzIoHOFx8TTli3ylOO395wulr5aDR",
        None,
        True,
    )


if __name__ == "__main__":
    asyncio.run(main())
