"""修复所有开仓的 SL/TP 到 0.4%/0.8%,并重新加载 LocalStopMonitor。"""

from __future__ import annotations

import asyncio

from sqlalchemy import select, update

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader

SL_PCT = 0.004  # 0.4%
TP_PCT = 0.008  # 0.8%


async def main() -> None:
    fixed = 0
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id)
            .where(Position.status == PositionStatus.open)
        )
        rows = r.all()
        print(f"=== 检查 {len(rows)} 个开仓的 SL/TP ===\n")
        for p, t in rows:
            cfg = (t.config or {}) if t else {}
            if cfg.get("is_testnet"):
                continue
            entry = float(p.entry_price or 0)
            if entry <= 0:
                continue
            side = (p.side or "long").lower()
            if side == "long":
                new_sl = round(entry * (1 - SL_PCT), 8)
                new_tp = round(entry * (1 + TP_PCT), 8)
            else:
                new_sl = round(entry * (1 + SL_PCT), 8)
                new_tp = round(entry * (1 - TP_PCT), 8)

            cur_sl = float(p.stop_loss_price or 0)
            cur_tp = float(p.take_profit_price or 0)
            sl_pct = abs((cur_sl - entry) / entry) * 100 if cur_sl else 0
            tp_pct = abs((cur_tp - entry) / entry) * 100 if cur_tp else 0

            needs_fix = (
                abs(sl_pct - SL_PCT * 100) > 0.05
                or abs(tp_pct - TP_PCT * 100) > 0.05
            )
            status = "FIX" if needs_fix else "ok"
            print(
                f"  [{status}] {p.exchange.value:<7} {p.symbol:<24} "
                f"entry={entry:.8f} "
                f"cur_SL={cur_sl:.8f}({sl_pct:.2f}%) cur_TP={cur_tp:.8f}({tp_pct:.2f}%) "
                f"-> new_SL={new_sl:.8f} new_TP={new_tp:.8f}"
            )
            if needs_fix:
                stmt = (
                    update(Position)
                    .where(Position.id == p.id)
                    .values(
                        stop_loss_price=new_sl,
                        take_profit_price=new_tp,
                        protection_mode="local_degraded",
                    )
                )
                await s.execute(stmt)
                fixed += 1
        await s.commit()

    print(f"\n✓ 修复 {fixed} 个持仓的 SL/TP")

    # 清除 LocalStopMonitor 缓存并重新加载
    print("\n=== 重新加载 LocalStopMonitor ===")
    from risk.local_stop_monitor import LocalStopMonitor
    monitor = LocalStopMonitor.get_instance()
    # 清空现有条目(旧的 SL/TP 已过时)
    async with monitor._lock:
        monitor._entries.clear()
    loaded = await monitor.reload_from_db()
    print(f"重新加载: {loaded} 个条目")

    entries = await monitor.list_entries()
    print(f"当前监控条目: {len(entries)} 个")
    for e in entries:
        sl_pct = abs((e.stop_loss - e.entry_price) / e.entry_price) * 100 if e.entry_price else 0
        tp_pct = abs((e.take_profit - e.entry_price) / e.entry_price) * 100 if e.entry_price else 0
        print(
            f"  {e.exchange_id:<7} {e.symbol:<24} {e.side:<5} "
            f"sl={e.stop_loss:.8f}({sl_pct:.2f}%) tp={e.take_profit:.8f}({tp_pct:.2f}%) "
            f"entry={e.entry_price:.8f}"
        )


if __name__ == "__main__":
    asyncio.run(main())
