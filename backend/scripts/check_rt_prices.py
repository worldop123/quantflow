"""检查开仓持仓的实时价格和盈亏百分比。"""
import asyncio
import ccxt.async_support as ccxt


async def check():
    # Entry prices from DB
    positions = [
        ("okx", "1INCH/USDT:USDT", 0.082580),
        ("okx", "ASTER/USDT:USDT", 0.622000),
        ("okx", "ATOM/USDT:USDT", 1.304000),
        ("binance", "1000000MOG/USDT:USDT", 0.101300),
        ("binance", "1000RATS/USDT:USDT", 0.025886),
    ]

    okx = ccxt.okx({"options": {"defaultType": "swap"}})
    bn = ccxt.binance({"options": {"defaultType": "swap"}})

    for ex, sym, entry in positions:
        try:
            if ex == "okx":
                t = await okx.fetch_ticker(sym)
            else:
                t = await bn.fetch_ticker(sym)
            last = t.get("last") or t.get("close")
            pct = (last - entry) / entry * 100
            tp_trigger = "✅ TP触发!" if pct >= 0.5 else ""
            sl_trigger = "❌ SL触发!" if pct <= -0.8 else ""
            print(f"{ex:8} {sym:20} entry={entry:.6f} last={last:.6f} pct={pct:+.3f}% {tp_trigger}{sl_trigger}")
        except Exception as e:
            print(f"{ex:8} {sym:20} ERROR: {e}")

    try:
        await okx.close()
    except Exception:
        pass
    try:
        await bn.close()
    except Exception:
        pass


asyncio.run(check())
