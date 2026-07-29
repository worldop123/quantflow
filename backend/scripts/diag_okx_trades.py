"""诊断 OKX 实盘交易为何胜率仅 16%。

分析最近 N 笔已平仓交易:
- 入场/平仓价、持仓时长、盈亏、平仓原因
- 是否集中在某些 symbol
- 止损/止盈触发分布
- 是否有反向开仓、追涨杀跌等问题
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader


async def main() -> None:
    async with AsyncSessionLocal() as s:
        # 取 OKX 实盘最近 60 笔已平仓交易
        r = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id)
            .where(
                Position.exchange == "okx",
                Position.status == PositionStatus.closed,
            )
            .order_by(Position.closed_at.desc().nullslast())
            .limit(60)
        )
        rows = r.all()
        if not rows:
            print("OKX 无已平仓交易")
            return

        print(f"=== OKX 实盘最近 {len(rows)} 笔已平仓交易 ===\n")

        # 按胜/负/平统计
        wins, losses, flats = 0, 0, 0
        total_pnl = 0.0
        symbol_stats: dict[str, list[float]] = defaultdict(list)
        reason_counter: Counter[str] = Counter()
        durations: list[float] = []  # 秒
        pnl_list: list[float] = []

        for p, t in rows:
            cfg = (t.config or {}) if t else {}
            if cfg.get("is_testnet"):
                continue
            pnl = float(p.realized_pnl or 0)
            total_pnl += pnl
            pnl_list.append(pnl)
            if pnl > 0.0001:
                wins += 1
            elif pnl < -0.0001:
                losses += 1
            else:
                flats += 1
            symbol_stats[p.symbol].append(pnl)
            reason = (p.protection_mode or "unknown")[:40]
            reason_counter[reason] += 1
            if p.opened_at and p.closed_at:
                dur = (p.closed_at - p.opened_at).total_seconds()
                durations.append(dur)

        total = wins + losses + flats
        wr = wins / total * 100 if total else 0
        print(f"胜={wins}  负={losses}  平={flats}  胜率={wr:.1f}%")
        print(f"累计 realized_pnl = {total_pnl:+.4f} USDT")
        if pnl_list:
            avg_win = sum(p for p in pnl_list if p > 0) / max(wins, 1)
            avg_loss = sum(p for p in pnl_list if p < 0) / max(losses, 1)
            print(f"平均盈利={avg_win:+.4f}  平均亏损={avg_loss:+.4f}  盈亏比={abs(avg_win/avg_loss) if avg_loss else 0:.2f}")
        if durations:
            avg_dur = sum(durations) / len(durations)
            print(f"平均持仓时长={avg_dur/60:.1f} 分钟  最长={max(durations)/60:.1f}分  最短={min(durations)/60:.1f}分")

        print("\n--- 平仓原因分布 ---")
        for reason, cnt in reason_counter.most_common():
            print(f"  {cnt:>3}x  {reason}")

        print("\n--- 各 symbol 盈亏(按累计 pnl 升序,最亏的在前) ---")
        sym_sorted = sorted(symbol_stats.items(), key=lambda kv: sum(kv[1]))
        for sym, pnls in sym_sorted[:20]:
            tot = sum(pnls)
            w = sum(1 for p in pnls if p > 0)
            l = sum(1 for p in pnls if p < 0)
            print(f"  {sym:<25} n={len(pnls):>2}  W/L={w}/{l}  pnl={tot:+.4f}")

        print("\n--- 最近 15 笔交易明细(按平仓时间倒序) ---")
        for p, t in rows[:15]:
            cfg = (t.config or {}) if t else {}
            if cfg.get("is_testnet"):
                continue
            pnl = float(p.realized_pnl or 0)
            entry = float(p.entry_price or 0)
            exit_p = float(p.current_price or 0)
            side = p.side or "?"
            dur_min = (
                (p.closed_at - p.opened_at).total_seconds() / 60
                if p.opened_at and p.closed_at
                else 0
            )
            pnl_pct = (exit_p - entry) / entry * 100 if entry > 0 else 0
            if side == "short":
                pnl_pct = -pnl_pct
            reason = (p.protection_mode or "?")[:25]
            opened = p.opened_at.strftime("%m-%d %H:%M") if p.opened_at else "?"
            print(
                f"  {opened}  {p.symbol:<22} {side:<5} "
                f"entry={entry:.6f} exit={exit_p:.6f} "
                f"pnl={pnl:+.4f} ({pnl_pct:+.2f}%) "
                f"{dur_min:.1f}m  [{reason}]"
            )


if __name__ == "__main__":
    asyncio.run(main())
