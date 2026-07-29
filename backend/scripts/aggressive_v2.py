"""进一步暴力优化:
- TP: 2%→1.5%(更易触发), SL: 0.5%→0.8%(抗噪音)
- 仓位: 20%→35%, 并发: 8→10
- K线: 5m→1m(信号频率5x), 快慢线: 5/20→3/10
- 同时更新策略代码 + 交易员配置 + 开仓SL/TP
"""

from __future__ import annotations

import asyncio

from sqlalchemy import select, update

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader, TraderStatus

LEVERAGE = 20
POSITION_PCT = 0.35
TP_PCT = 0.015
SL_PCT = 0.008
MAX_CONCURRENT = 10
TIMEFRAME = "1m"
FAST_PERIOD = 3
SLOW_PERIOD = 10


async def main():
    async with AsyncSessionLocal() as s:
        # 1. 更新交易员配置
        print("=== 1. 更新交易员配置 ===")
        r = await s.execute(select(Trader).where(Trader.status == TraderStatus.running))
        for t in r.scalars().all():
            cfg = dict(t.config or {})
            if cfg.get("is_testnet"):
                continue
            cfg["leverage"] = LEVERAGE
            cfg["timeframe"] = TIMEFRAME
            cfg["position_size_pct"] = POSITION_PCT
            cfg["min_stop_loss_pct"] = SL_PCT
            cfg["micro_profit_threshold_pct"] = TP_PCT
            cfg["max_concurrent_positions"] = MAX_CONCURRENT
            cfg["agent_debate_rounds"] = 0
            cfg["fast_period"] = FAST_PERIOD
            cfg["slow_period"] = SLOW_PERIOD
            cfg["atr_period"] = 7
            cfg["atr_stop_multiple"] = 1.0
            t.config = cfg
            print(f"  {t.name} ({t.exchange.value}): "
                  f"tf→{TIMEFRAME} pos→{POSITION_PCT*100:.0f}% "
                  f"TP→{TP_PCT*100:.1f}% SL→{SL_PCT*100:.1f}% "
                  f"并发→{MAX_CONCURRENT}")
        await s.commit()
        print()

        # 2. 修复所有开仓SL/TP
        print("=== 2. 修复开仓 SL/TP ===")
        r = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id)
            .where(Position.status == PositionStatus.open)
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
            else:
                new_sl = round(entry * (1 + SL_PCT), 8)
                new_tp = round(entry * (1 - TP_PCT), 8)

            cur_sl = float(p.stop_loss_price or 0)
            cur_tp = float(p.take_profit_price or 0)
            sl_pct_old = abs((cur_sl - entry) / entry) * 100 if cur_sl else 0
            tp_pct_old = abs((cur_tp - entry) / entry) * 100 if cur_tp else 0

            needs_fix = (
                abs(sl_pct_old - SL_PCT * 100) > 0.05
                or abs(tp_pct_old - TP_PCT * 100) > 0.05
            )
            status = "FIX" if needs_fix else "ok"
            print(
                f"  [{status}] {p.exchange.value:<7} {p.symbol:<24} "
                f"SL:{sl_pct_old:.2f}%→{SL_PCT*100:.1f}% "
                f"TP:{tp_pct_old:.2f}%→{TP_PCT*100:.1f}% "
                f"entry={entry:.8f}"
            )
            if needs_fix:
                await s.execute(
                    update(Position)
                    .where(Position.id == p.id)
                    .values(
                        stop_loss_price=new_sl,
                        take_profit_price=new_tp,
                        protection_mode="local_degraded",
                    )
                )
                fixed += 1
        await s.commit()
        print(f"\n✓ 修复 {fixed} 个开仓\n")

    # 3. 重新加载 LocalStopMonitor
    print("=== 3. 重新加载 LocalStopMonitor ===")
    from risk.local_stop_monitor import LocalStopMonitor
    monitor = LocalStopMonitor.get_instance()
    async with monitor._lock:
        monitor._entries.clear()
    loaded = await monitor.reload_from_db()
    entries = await monitor.list_entries()
    print(f"当前监控: {len(entries)} 个条目")
    for e in entries:
        sl_pct_e = abs((e.stop_loss - e.entry_price) / e.entry_price) * 100 if e.entry_price else 0
        tp_pct_e = abs((e.take_profit - e.entry_price) / e.entry_price) * 100 if e.entry_price else 0
        print(
            f"  {e.exchange_id:<7} {e.symbol:<24} "
            f"SL={e.stop_loss:.8f}({sl_pct_e:.2f}%) TP={e.take_profit:.8f}({tp_pct_e:.2f}%)"
        )

    notional = 20 * LEVERAGE * POSITION_PCT
    tp_profit = notional * TP_PCT
    sl_loss = notional * SL_PCT
    be_wr = SL_PCT / (TP_PCT + SL_PCT) * 100
    print(f"\n=== 优化完成 ===")
    print(f"参数: {LEVERAGE}x 杠杆, {POSITION_PCT*100:.0f}% 仓位, "
          f"{TP_PCT*100:.1f}% TP, {SL_PCT*100:.1f}% SL, "
          f"{MAX_CONCURRENT} 并发, {TIMEFRAME} K线")
    print(f"单笔: TP=+${tp_profit:.2f} SL=-${sl_loss:.2f} "
          f"盈亏平衡胜率={be_wr:.0f}%")
    print(f"200U: 约需 {200/(tp_profit*0.44 - sl_loss*0.56):.0f} 笔 (44%胜率)")


asyncio.run(main())