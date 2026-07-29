"""快速检查关键持仓的实时价格,对比 SL/TP 触发距离。"""
import asyncio
import uuid

from execution.connection_manager import get_connection_manager
from common.models import Exchange

TENANT_ID = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")

# (exchange, symbol, entry_price, stop_loss, take_profit, side)
POSITIONS = [
    ("okx", "INFQ/USDT:USDT", 9.838625, 9.691046, 10.23217, "long"),
    ("okx", "USAR/USDT:USDT", 15.02, 14.7947, 15.6208, "long"),
    ("okx", "ADBE/USDT:USDT", 238.9, 235.3165, 248.456, "long"),
    ("okx", "SNOW/USDT:USDT", 273.2, 269.102, 284.128, "long"),
    ("binance", "1000XEC/USDT:USDT", 0.00665896, 0.00655907, 0.00692532, "long"),
    ("binance", "ACH/USDT:USDT", 0.00431, 0.00424535, 0.0044824, "long"),
    ("binance", "0G/USDT:USDT", 0.1778, 0.17258929, 0.184808, "long"),
    ("binance", "1000RATS/USDT:USDT", 0.02588631, 0.025498, 0.026922, "long"),
]


async def main():
    cm = get_connection_manager()
    # 微利止盈阈值(与 config.py 一致)
    micro_tp = 0.015

    for ex_name, ex_id in [("OKX", Exchange.okx), ("Binance", Exchange.binance)]:
        conn = await cm.get_connection(TENANT_ID, ex_id, is_testnet=False)
        x = conn.adapter._ccxt
        x.options["defaultType"] = "swap"
        print(f"\n=== {ex_name} ===")
        for ex, sym, entry, sl, tp, side in POSITIONS:
            if ex != ex_name.lower():
                continue
            try:
                t = await x.fetch_ticker(sym)
                price = float(t["last"])
                # 计算盈亏百分比(价格级)
                if side == "long":
                    pnl_pct = (price - entry) / entry * 100
                else:
                    pnl_pct = (entry - price) / entry * 100
                # 距 SL/TP 距离
                sl_dist = (price - sl) / price * 100 if side == "long" else (sl - price) / price * 100
                tp_price = entry * (1 + micro_tp) if side == "long" else entry * (1 - micro_tp)
                tp_dist = (tp_price - price) / price * 100 if side == "long" else (price - tp_price) / price * 100
                status = "微利TP!" if pnl_pct >= micro_tp * 100 else ("止损!" if sl_dist <= 0 else "")
                print(f"  {sym}: price={price} entry={entry} pnl={pnl_pct:+.2f}% "
                      f"SL_dist={sl_dist:+.2f}% TP(1.5%)_dist={tp_dist:+.2f}% {status}")
            except Exception as e:
                print(f"  {sym}: ERR {e}")
        await x.close()


if __name__ == "__main__":
    asyncio.run(main())
