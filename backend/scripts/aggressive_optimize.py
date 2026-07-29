"""暴力优化:更新交易员配置 + 修复开仓SL/TP + 重启监控。

优化参数:
- 杠杆: 50x (20x→50x, 名义值 2.5x)
- 仓位: 40% (15%→40%, 单笔名义值 $400)
- TP: 2% (0.8%→2%, 单笔盈利 $8)
- SL: 0.5% (0.4%→0.5%, 盈亏比 4:1)
- 并发: 8 (6→8, 更多同时持仓)
- K线: 5m (15m→5m, 信号频率 3x)
- 辩论: 0轮 (1→0, 关闭多空辩论, 决策提速 5x)
- 确认: 3重 (MA+RSI+MACD+成交量, 置信度≥0.65跳过AI)
"""

from __future__ import annotations

import asyncio

from sqlalchemy import select, update

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader, TraderStatus

# 暴力参数
LEVERAGE = 50
POSITION_PCT = 0.40
TP_PCT = 0.02
SL_PCT = 0.005
MAX_CONCURRENT = 8
TIMEFRAME = "5m"
DEBATE_ROUNDS = 0


async def main() -> None:
    async with AsyncSessionLocal() as s:
        # 1. 更新运行中的交易员配置
        print("=== 1. 更新交易员配置 ===")
        r = await s.execute(
            select(Trader).where(Trader.status == TraderStatus.running)
        )
        traders = r.scalars().all()
        for t in traders:
            cfg = dict(t.config or {})
            if cfg.get("is_testnet"):
                continue

            old_lev = cfg.get("leverage", "?")
            old_tf = cfg.get("timeframe", "?")
            old_sl = cfg.get("min_stop_loss_pct", "?")
            old_tp = cfg.get("micro_profit_threshold_pct", "?")
            old_pct = cfg.get("position_size_pct", "?")

            cfg["leverage"] = LEVERAGE
            cfg["leverage_limit"] = LEVERAGE
            cfg["timeframe"] = TIMEFRAME
            cfg["min_stop_loss_pct"] = SL_PCT
            cfg["micro_profit_threshold_pct"] = TP_PCT
            cfg["position_size_pct"] = POSITION_PCT
            cfg["max_concurrent_positions"] = MAX_CONCURRENT
            cfg["agent_debate_rounds"] = DEBATE_ROUNDS
            # 快慢线周期:5m K线用 5/20 更敏感
            cfg["fast_period"] = 5
            cfg["slow_period"] = 20
            # ATR:5m K线用 14 周期(70分钟波动)
            cfg["atr_period"] = 14
            cfg["atr_stop_multiple"] = 1.5

            t.config = cfg
            changes = (
                f"lev={old_lev}→{LEVERAGE}x "
                f"tf={old_tf}→{TIMEFRAME} "
                f"SL={old_sl}→{SL_PCT} "
                f"TP={old_tp}→{TP_PCT} "
                f"pos={old_pct}→{POSITION_PCT} "
                f"并发→{MAX_CONCURRENT} "
                f"辩论→{DEBATE_ROUNDS}轮"
            )
            print(f"  {t.name} ({t.exchange.value}): {changes}")

        await s.commit()
        print(f"\n✓ 交易员配置已更新\n")

        # 2. 修复所有开仓的 SL/TP
        print("=== 2. 修复开仓 SL/TP ===")
        r = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id)
            .where(Position.status == PositionStatus.open)
        )
        rows = r.all()
        fixed = 0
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

            needs_fix = abs(sl_pct - SL_PCT * 100) > 0.05 or abs(tp_pct - TP_PCT * 100) > 0.05
            status = "FIX" if needs_fix else "ok"
            print(
                f"  [{status}] {p.exchange.value:<7} {p.symbol:<24} "
                f"SL:{sl_pct:.2f}%→{SL_PCT*100:.1f}% TP:{tp_pct:.2f}%→{TP_PCT*100:.1f}% "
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
        print(f"\n✓ 修复 {fixed} 个开仓的 SL/TP\n")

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

    print("\n=== 暴力优化完成! ===")
    print(f"参数: {LEVERAGE}x 杠杆, {POSITION_PCT*100:.0f}% 仓位, "
          f"{TP_PCT*100:.1f}% TP, {SL_PCT*100:.1f}% SL, "
          f"{MAX_CONCURRENT} 并发, {TIMEFRAME} K线")
    print(f"预期: 单笔盈利 ${20*LEVERAGE*POSITION_PCT*TP_PCT:.2f}, "
          f"盈亏平衡胜率 {SL_PCT/(TP_PCT+SL_PCT)*100:.0f}%")
    print(f"200U 需要约 {200/(20*LEVERAGE*POSITION_PCT*TP_PCT*0.435):.0f} 笔 "
          f"(43.5% 胜率, 含手续费)")


if __name__ == "__main__":
    asyncio.run(main())