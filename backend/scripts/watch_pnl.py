"""持续监控实盘 P&L,每 60s 刷新一次,记录变化。

用法:
    python -m scripts.watch_pnl            # 默认 60s 循环
    python -m scripts.watch_pnl --loop 30  # 30s 循环

监控内容:
- 实盘 P&L 汇总(realized + unrealized → net)
- 当前 open 持仓明细(距离 SL/TP 的百分比)
- 检测新开仓 / 平仓事件(持仓数变化时高亮)
- 进度条:距 +200 USDT 目标
"""
from __future__ import annotations

import argparse
import asyncio
import os
from datetime import datetime, timezone

from sqlalchemy import func, select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Position, PositionStatus, Trader


async def snapshot() -> dict:
    """获取当前实盘 P&L 快照。"""
    async with AsyncSessionLocal() as session:
        # 汇总
        stmt = (
            select(
                Trader.exchange,
                Position.status,
                func.count(Position.id).label("cnt"),
                func.coalesce(func.sum(Position.realized_pnl), 0).label("realized"),
                func.coalesce(func.sum(Position.unrealized_pnl), 0).label("unrealized"),
            )
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False))
            .group_by(Trader.exchange, Position.status)
            .order_by(Trader.exchange, Position.status)
        )
        result = await session.execute(stmt)
        rows = result.all()

        # open 持仓明细
        open_stmt = (
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.open)
            .order_by(Position.exchange, Position.symbol)
        )
        open_result = await session.execute(open_stmt)
        open_positions = []
        for pos, trader in open_result.all():
            entry = float(pos.entry_price or 0)
            cur = float(pos.current_price or 0)
            sl = float(pos.stop_loss_price or 0)
            tp = float(pos.take_profit_price or 0)
            pnl_pct = 0.0
            if entry > 0 and cur > 0:
                pnl_pct = (cur - entry) / entry * 100
            sl_dist = 0.0
            if sl > 0 and cur > 0:
                sl_dist = (cur - sl) / cur * 100
            tp_dist = 0.0
            if tp > 0 and cur > 0:
                tp_dist = (tp - cur) / cur * 100
            open_positions.append({
                "ex": trader.exchange.value,
                "symbol": pos.symbol,
                "entry": entry,
                "cur": cur,
                "pnl_pct": pnl_pct,
                "pnl_usd": float(pos.unrealized_pnl or 0),
                "sl_dist_pct": sl_dist,
                "tp_dist_pct": tp_dist,
            })

        total_real = 0.0
        total_unreal = 0.0
        for r in rows:
            if r[1].value == "closed":
                total_real += float(r[3])
            else:
                total_unreal += float(r[4])

        return {
            "rows": rows,
            "total_real": total_real,
            "total_unreal": total_unreal,
            "net": total_real + total_unreal,
            "open_count": len(open_positions),
            "open_positions": open_positions,
        }


async def main(loop_interval: int = 60) -> None:
    prev_open_count = -1
    prev_net = None
    iteration = 0

    while True:
        iteration += 1
        try:
            snap = await snapshot()
            now = datetime.now(tz=timezone.utc).strftime("%H:%M:%S UTC")
            net = snap["net"]
            target = 200.0

            # 变化检测
            net_change = ""
            if prev_net is not None:
                delta = net - prev_net
                if abs(delta) > 0.001:
                    net_change = f"  Δ={delta:+.4f}"

            new_pos_alert = ""
            if prev_open_count >= 0 and snap["open_count"] != prev_open_count:
                diff = snap["open_count"] - prev_open_count
                new_pos_alert = f"  ⚡持仓变化{'+'if diff>0 else ''}{diff}"

            print(f"\n{'='*72}")
            print(f"[#{iteration}] {now}  net={net:+.4f} USDT{net_change}{new_pos_alert}")
            print(f"{'='*72}")

            for r in snap["rows"]:
                ex = r[0].value
                st = r[1].value
                cnt = r[2]
                real = float(r[3])
                unreal = float(r[4])
                print(f"  {ex:<8} {st:<8} cnt={cnt:>3}  real={real:+.4f}  unreal={unreal:+.4f}")

            progress = max(0.0, (net / target) * 100) if net > 0 else 0.0
            bar_len = 30
            filled = int(progress / 100 * bar_len)
            bar = "█" * filled + "░" * (bar_len - filled)
            print(f"  目标 +200 USDT  [{bar}] {progress:.2f}%  距离 {target - net:+.4f}")

            if snap["open_positions"]:
                print(f"  --- Open {snap['open_count']} positions ---")
                for p in snap["open_positions"]:
                    alert = ""
                    if p["sl_dist_pct"] < 0.3:
                        alert = " ⚠️NEAR_SL"
                    elif p["tp_dist_pct"] < 0.5:
                        alert = " 🎯NEAR_TP"
                    elif p["pnl_pct"] > 0:
                        alert = " ✅HOLDING_PROFIT"
                    print(
                        f"  {p['ex']:<7} {p['symbol']:<22} "
                        f"pnl={p['pnl_pct']:+.2f}%(${p['pnl_usd']:+.4f}) "
                        f"SL={p['sl_dist_pct']:.1f}% TP={p['tp_dist_pct']:.1f}%{alert}"
                    )

            prev_open_count = snap["open_count"]
            prev_net = net

        except Exception as exc:
            print(f"[ERROR] {exc}")

        await asyncio.sleep(loop_interval)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", type=int, default=60, help="轮询间隔(秒)")
    args = parser.parse_args()
    try:
        asyncio.run(main(args.loop))
    except KeyboardInterrupt:
        print("\n监控已停止")
