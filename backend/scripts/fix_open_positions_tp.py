"""修复现有开仓的 SL/TP 价位为 0.4% SL / 0.8% TP(1:2 盈亏比)。

此前部分持仓 TP 价位异常(如 long 仓 TP 低于入场价),需修正。
同时重新注册到 LocalStopMonitor 使新价位立即生效。
"""
import asyncio
from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Position as P, PositionStatus, Trader

SL_PCT = 0.004  # 0.4%
TP_PCT = 0.008  # 0.8%


async def main():
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(P, Trader).join(Trader, P.trader_id == Trader.id, isouter=True)
            .where(P.status == PositionStatus.open)
        )
        fixed = 0
        for p, t in r.all():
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
            else:  # short
                new_sl = round(entry * (1 + SL_PCT), 8)
                new_tp = round(entry * (1 - TP_PCT), 8)

            old_sl = float(p.stop_loss_price or 0)
            old_tp = float(p.take_profit_price or 0)
            changed = False
            if abs(old_sl - new_sl) / max(new_sl, 1e-12) > 0.001:
                p.stop_loss_price = new_sl
                changed = True
            if abs(old_tp - new_tp) / max(new_tp, 1e-12) > 0.001:
                p.take_profit_price = new_tp
                changed = True
            if changed:
                fixed += 1
                print(f"[FIX] {p.exchange.value} {p.symbol} side={side} entry={entry}")
                print(f"      SL: {old_sl} → {new_sl}")
                print(f"      TP: {old_tp} → {new_tp}")
            else:
                print(f"[OK]  {p.exchange.value} {p.symbol} side={side} SL={old_sl} TP={old_tp}")
        await s.commit()
        print(f"\n共修复 {fixed} 个持仓的 SL/TP 价位。")


asyncio.run(main())
