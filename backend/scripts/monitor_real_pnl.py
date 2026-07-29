"""实时监控实盘 P&L 与持仓状态(循环版)。

用法:
    python -m scripts.monitor_real_pnl            # 单次查询
    python -m scripts.monitor_real_pnl --loop 30  # 每 30s 循环查询

仅查询实盘(is_testnet=False),排除模拟盘 / 回测数据。
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone

from sqlalchemy import func, select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Position, PositionStatus, Trader


async def query_pnl_summary() -> None:
    """查询实盘 P&L 汇总 + 当前持仓明细。"""
    async with AsyncSessionLocal() as session:
        # 汇总:实盘按交易所 + 状态分组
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

        now = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        print(f"\n{'=' * 70}")
        print(f"实盘 P&L 汇总 @ {now}")
        print(f"{'=' * 70}")
        print(f"{'exchange':<10} | {'status':<8} | {'cnt':>3} | {'realized':>10} | {'unrealized':>12}")
        print("-" * 70)
        total_real = 0.0
        total_unreal = 0.0
        for r in rows:
            ex = r[0].value
            st = r[1].value
            cnt = r[2]
            real = float(r[3])
            unreal = float(r[4])
            print(f"{ex:<10} | {st:<8} | {cnt:>3} | {real:>10.4f} | {unreal:>12.4f}")
            if st == "closed":
                total_real += real
            else:
                total_unreal += unreal
        print("-" * 70)
        net = total_real + total_unreal
        target = 200.0
        progress = max(0.0, (net / target) * 100) if net > 0 else 0.0
        print(
            f"TOTAL  realized={total_real:+.4f}  unrealized={total_unreal:+.4f}  "
            f"net={net:+.4f} USDT"
        )
        print(f"目标 +200 USDT  进度: {progress:.2f}%  距离: {target - net:+.4f}")

        # 当前 open 持仓明细
        open_stmt = (
            select(
                Trader.exchange,
                Position.symbol,
                Position.side,
                Position.entry_price,
                Position.current_price,
                Position.amount,
                Position.unrealized_pnl,
                Position.stop_loss_price,
                Position.take_profit_price,
                Position.opened_at,
            )
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.open)
            .order_by(Trader.exchange, Position.opened_at.desc())
        )
        open_result = await session.execute(open_stmt)
        open_rows = open_result.all()

        print(f"\n{'=' * 70}")
        print(f"当前 open 持仓 ({len(open_rows)} 个)")
        print(f"{'=' * 70}")
        if not open_rows:
            print("  (无 open 持仓)")
        else:
            print(
                f"{'ex':<8} | {'symbol':<22} | {'side':<5} | {'entry':>12} | "
                f"{'cur':>12} | {'pnl%':>7} | {'pnl$':>9} | {'SL':>12} | {'TP':>12}"
            )
            print("-" * 130)
            for r in open_rows:
                ex = r[0].value
                sym = r[1]
                side = r[2] or "long"
                entry = float(r[3] or 0)
                cur = float(r[4] or 0)
                amt = float(r[5] or 0)
                pnl = float(r[6] or 0)
                sl = float(r[7] or 0) if r[7] is not None else None
                tp = float(r[8] or 0) if r[8] is not None else None
                pnl_pct = 0.0
                if entry > 0 and cur > 0:
                    if side == "long":
                        pnl_pct = (cur - entry) / entry * 100
                    else:
                        pnl_pct = (entry - cur) / entry * 100
                sl_str = f"{sl:.6g}" if sl else "-"
                tp_str = f"{tp:.6g}" if tp else "-"
                print(
                    f"{ex:<8} | {sym:<22} | {side:<5} | {entry:>12.6g} | "
                    f"{cur:>12.6g} | {pnl_pct:>+7.2f} | {pnl:>+9.4f} | "
                    f"{sl_str:>12} | {tp_str:>12}"
                )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--loop", type=float, default=0.0, help="循环间隔(秒),0=单次查询"
    )
    args = parser.parse_args()

    if args.loop <= 0:
        await query_pnl_summary()
        return

    while True:
        try:
            await query_pnl_summary()
        except Exception as exc:  # noqa: BLE001
            print(f"查询异常: {exc}")
        await asyncio.sleep(args.loop)


if __name__ == "__main__":
    asyncio.run(main())
