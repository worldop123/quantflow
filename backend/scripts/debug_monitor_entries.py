"""检查 local_stop_monitor 内存中的条目状态。"""
import asyncio
from risk.local_stop_monitor import LocalStopMonitor


async def main():
    monitor = LocalStopMonitor.get_instance()
    # 等待监控器初始化
    await asyncio.sleep(1)

    async with monitor._lock:
        entries = list(monitor._entries.values())

    print(f"=== 监控器内存条目 ({len(entries)}) ===")
    for e in entries:
        print(f"  {e.exchange_id:8} {e.symbol:20} side={e.side} "
              f"entry={e.entry_price:.6f} sl={e.stop_loss:.6f} "
              f"tp={e.take_profit:.6f} amt={e.amount}")

    # 检查 settings
    from common.config import settings
    print(f"\nsettings.micro_profit_threshold_pct = {settings.micro_profit_threshold_pct}")

    # 手动模拟微利止盈检查
    print("\n=== 模拟微利止盈检查 ===")
    import ccxt.async_support as ccxt
    okx = ccxt.okx({"options": {"defaultType": "swap"}})
    bn = ccxt.binance({"options": {"defaultType": "swap"}})
    for e in entries:
        try:
            if e.exchange_id == "okx":
                t = await okx.fetch_ticker(e.symbol)
            else:
                t = await bn.fetch_ticker(e.symbol)
            price = float(t.get("last") or t.get("close") or 0)
            if e.entry_price > 0 and e.side == "long":
                pct = (price - e.entry_price) / e.entry_price
                tp = pct >= settings.micro_profit_threshold_pct
                print(f"  {e.exchange_id:8} {e.symbol:20} entry={e.entry_price:.6f} "
                      f"price={price:.6f} pct={pct*100:.3f}% "
                      f"threshold={settings.micro_profit_threshold_pct*100:.1f}% "
                      f"{'✅ TP!' if tp else '❌ no'}")
            else:
                print(f"  {e.exchange_id:8} {e.symbol:20} entry={e.entry_price:.6f} "
                      f"price={price:.6f} (entry_price=0, skip)")
        except Exception as exc:
            print(f"  {e.exchange_id:8} {e.symbol:20} ERROR: {exc}")

    try:
        await okx.close()
    except Exception:
        pass
    try:
        await bn.close()
    except Exception:
        pass


asyncio.run(main())
