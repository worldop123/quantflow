"""更新实盘交易员的风险参数:TP 0.5%→0.8%(1:2 盈亏比)。"""
import asyncio
from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader

LIVE_TRADERS = [
    "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172",  # OKX 实盘
    "73e71cda-f333-4802-9d94-818f4d8d6d84",  # Binance 实盘
]


async def main():
    async with AsyncSessionLocal() as s:
        for tid in LIVE_TRADERS:
            t = await s.get(Trader, tid)
            if not t:
                print(f"[SKIP] {tid} 不存在")
                continue
            cfg = t.config or {}
            old_tp = cfg.get("micro_profit_threshold_pct", "?")
            old_sl = cfg.get("min_stop_loss_pct", "?")
            # 更新为 1:2 盈亏比
            cfg["micro_profit_threshold_pct"] = 0.008  # 0.8% TP
            cfg["min_stop_loss_pct"] = 0.004  # 0.4% SL
            cfg["stop_loss_pct"] = 0.004
            t.config = cfg
            print(f"[OK] {t.name}")
            print(f"     micro_profit: {old_tp} → {cfg['micro_profit_threshold_pct']}")
            print(f"     min_stop_loss: {old_sl} → {cfg['min_stop_loss_pct']}")
            print(f"     leverage={cfg.get('leverage')} pos%={cfg.get('position_size_pct')}")
        await s.commit()
        print()
        print("DB 已更新。需重启交易员使新参数生效。")


asyncio.run(main())
