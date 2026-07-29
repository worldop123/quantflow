"""检查并修复开仓的 protection_mode,然后重新加载 LocalStopMonitor。"""

from __future__ import annotations

import asyncio

from sqlalchemy import select, update

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader


async def main() -> None:
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id)
            .where(Position.status == PositionStatus.open)
        )
        rows = r.all()
        print(f"=== 检查 {len(rows)} 个开仓的 protection_mode ===\n")
        to_fix = []
        for p, t in rows:
            cfg = (t.config or {}) if t else {}
            if cfg.get("is_testnet"):
                continue
            pm = p.protection_mode or "NULL"
            sl = p.stop_loss_price
            tp = p.take_profit_price
            print(
                f"  {p.exchange.value:<7} {p.symbol:<24} "
                f"protection_mode={pm:<20} "
                f"SL={sl} TP={tp}"
            )
            # 需要修复:protection_mode 不是 local_degraded,或 SL/TP 为 NULL
            if pm != "local_degraded" or sl is None or tp is None:
                to_fix.append((p, t))

        if not to_fix:
            print("\n✓ 所有开仓 protection_mode 正确")
        else:
            print(f"\n!!! {len(to_fix)} 个开仓需要修复 protection_mode")
            for p, t in to_fix:
                cfg = (t.config or {}) if t else {}
                if cfg.get("is_testnet"):
                    continue
                # 计算 SL/TP(0.4% / 0.8%)
                entry = float(p.entry_price or 0)
                if entry <= 0:
                    print(f"  跳过 {p.symbol}: entry_price=0")
                    continue
                side = (p.side or "long").lower()
                if side == "long":
                    new_sl = round(entry * (1 - 0.004), 8)
                    new_tp = round(entry * (1 + 0.008), 8)
                else:
                    new_sl = round(entry * (1 + 0.004), 8)
                    new_tp = round(entry * (1 - 0.008), 8)
                print(
                    f"  修复 {p.exchange.value} {p.symbol}: "
                    f"SL {p.stop_loss_price} -> {new_sl}, "
                    f"TP {p.take_profit_price} -> {new_tp}, "
                    f"mode -> local_degraded"
                )
                stmt = (
                    update(Position)
                    .where(Position.id == p.id)
                    .values(
                        protection_mode="local_degraded",
                        stop_loss_price=new_sl,
                        take_profit_price=new_tp,
                    )
                )
                await s.execute(stmt)
            await s.commit()
            print("\n✓ DB 已更新")

    # 重新加载 LocalStopMonitor
    print("\n=== 重新加载 LocalStopMonitor ===")
    from risk.local_stop_monitor import LocalStopMonitor
    monitor = LocalStopMonitor.get_instance()
    loaded = await monitor.reload_from_db()
    print(f"重新加载: {loaded} 个条目")

    entries = await monitor.list_entries()
    print(f"当前监控条目: {len(entries)} 个")
    for e in entries:
        print(
            f"  {e.exchange_id:<7} {e.symbol:<24} {e.side:<5} "
            f"sl={e.stop_loss:.6f} tp={e.take_profit:.6f} "
            f"entry={e.entry_price:.6f} amt={e.amount:.6f}"
        )


if __name__ == "__main__":
    asyncio.run(main())
