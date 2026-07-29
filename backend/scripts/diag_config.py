"""诊断实盘交易员配置 + 持仓 TP/SL 水位。"""
from __future__ import annotations

import asyncio

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Position, PositionStatus, Trader

UNSET = "<<unset>>"


async def main() -> None:
    async with AsyncSessionLocal() as session:
        # 1. 交易员配置
        q = select(Trader, ApiKey.exchange, ApiKey.is_testnet).join(
            ApiKey, Trader.api_key_id == ApiKey.id
        ).where(ApiKey.is_testnet.is_(False))
        rows = (await session.execute(q)).all()
        print("=" * 72)
        print("实盘交易员配置")
        print("=" * 72)
        for t, ex, testnet in rows:
            cfg = t.config or {}
            print(f"\n--- {t.name} | {ex.value} | status={t.status.value} ---")
            for k in [
                "micro_profit_threshold_pct",
                "take_profit_pct",
                "stop_loss_pct",
                "position_size_pct",
                "max_concurrent_positions_per_trader",
                "exclude_non_crypto",
                "strategy",
                "timeframe",
            ]:
                v = cfg.get(k, UNSET)
                print(f"  {k} = {v}")

        # 2. 当前 open 持仓的 TP/SL 水位
        print("\n" + "=" * 72)
        print("当前 open 持仓 TP/SL 水位")
        print("=" * 72)
        q2 = (
            select(Position, Trader.exchange, Trader.name)
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.open)
            .order_by(Trader.exchange, Position.symbol)
        )
        open_rows = (await session.execute(q2)).all()
        for p, ex, tname in open_rows:
            entry = float(p.entry_price or 0)
            cur = float(p.current_price or 0)
            sl = float(p.stop_loss_price or 0)
            tp = float(p.take_profit_price or 0)
            if entry > 0 and cur > 0:
                pnl_pct = (cur - entry) / entry * 100
                sl_dist = (sl - cur) / cur * 100 if sl > 0 else 0
                tp_dist = (tp - cur) / cur * 100 if tp > 0 else 0
            else:
                pnl_pct = sl_dist = tp_dist = 0
            print(
                f"  {ex.value:<7} {p.symbol:<22} entry={entry:.6f} cur={cur:.6f} "
                f"SL={sl:.6f}({sl_dist:+.2f}%) TP={tp:.6f}({tp_dist:+.2f}%) "
                f"pnl={pnl_pct:+.2f}%"
            )

        # 3. 最近 10 笔平仓的盈亏 + notes
        print("\n" + "=" * 72)
        print("最近 10 笔平仓 (含 notes/close 信息)")
        print("=" * 72)
        from sqlalchemy import desc

        q3 = (
            select(Position, Trader.exchange)
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.closed)
            .order_by(desc(Position.closed_at))
            .limit(10)
        )
        closed_rows = (await session.execute(q3)).all()
        for p, ex in closed_rows:
            rp = float(p.realized_pnl or 0)
            flag = "✅" if rp >= 0 else "❌"
            ep = float(p.entry_price or 0)
            cp = float(p.current_price or 0)
            if ep > 0 and cp > 0:
                pct = (cp - ep) / ep * 100
            else:
                pct = 0
            closed_at = p.closed_at.strftime("%H:%M:%S") if p.closed_at else "-"
            print(
                f"  {flag} {ex.value:<7} {p.symbol:<22} pnl={rp:+.4f} "
                f"pct={pct:+.2f}% ghost={p.is_ghost} closed={closed_at}"
            )


if __name__ == "__main__":
    asyncio.run(main())
