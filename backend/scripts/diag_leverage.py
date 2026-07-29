"""诊断实际杠杆与保证金配置。"""
from __future__ import annotations

import asyncio

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Position, PositionStatus, Trader

UNSET = "<<unset>>"


async def main() -> None:
    async with AsyncSessionLocal() as session:
        # 1. 交易员杠杆与资金
        q = (
            select(Trader, ApiKey.exchange)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Trader.status == "running")
        )
        rows = (await session.execute(q)).all()
        print("=" * 72)
        print("实盘运行中交易员 - 杠杆与资金配置")
        print("=" * 72)
        for t, ex in rows:
            cfg = t.config or {}
            print(f"\n--- {t.name} | {ex.value} ---")
            print(f"  capital_usd (DB)   = {t.capital_usd}")
            print(f"  leverage (config)  = {cfg.get('leverage', UNSET)}")
            print(f"  position_size_pct  = {cfg.get('position_size_pct', UNSET)}")
            print(f"  max_concurrent     = {cfg.get('max_concurrent_positions_per_trader', UNSET)}")
            cap = float(t.capital_usd or 0)
            lev = float(cfg.get("leverage", 1) or 1)
            pct = float(cfg.get("position_size_pct", 0.15) or 0.15)
            mx = float(cfg.get("max_concurrent_positions_per_trader", 4) or 4)
            pos_capital = cap * pct
            notional = pos_capital * lev
            margin_rate = 1 / lev if lev > 0 else 0
            print(f"  -> 每仓资金 = {cap} * {pct} = {pos_capital:.4f}")
            print(f"  -> 名义价值 = {pos_capital:.4f} * {lev} = {notional:.4f}")
            print(f"  -> 保证金率 = 1/{lev} = {margin_rate:.2%}")
            print(f"  -> 总仓位资金 = {pos_capital * mx:.4f} / 资金 {cap:.4f} = {pos_capital * mx / cap * 100 if cap > 0 else 0:.1f}%")

        # 2. 当前 open 持仓实际保证金
        print("\n" + "=" * 72)
        print("当前 open 持仓 - 实际保证金与杠杆")
        print("=" * 72)
        q2 = (
            select(Position, Trader.exchange)
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.open)
            .order_by(Trader.exchange, Position.symbol)
        )
        open_rows = (await session.execute(q2)).all()
        for p, ex in open_rows:
            entry = float(p.entry_price or 0)
            amt = float(p.amount or 0)
            notional = entry * amt
            margin = float(p.margin or 0)
            lev_db = int(p.leverage or 1)
            margin_rate = margin / notional if notional > 0 else 0
            eff_lev = notional / margin if margin > 0 else 0
            print(
                f"  {ex.value:<7} {p.symbol:<22} lev(db)={lev_db} "
                f"notional=${notional:.4f} margin=${margin:.4f} "
                f"margin_rate={margin_rate:.2%} eff_lev={eff_lev:.1f}x"
            )


if __name__ == "__main__":
    asyncio.run(main())
