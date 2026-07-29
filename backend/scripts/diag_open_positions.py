"""诊断当前所有实盘开仓:检查是否仍有股票、参数是否正确、盈亏分布。"""

from __future__ import annotations

import asyncio
from datetime import datetime

from sqlalchemy import select

from common.crypto_filter import is_crypto_symbol
from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader


async def main() -> None:
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Position, Trader)
            .join(Trader, Position.trader_id == Trader.id)
            .where(Position.status == PositionStatus.open)
            .order_by(Position.exchange, Position.opened_at.desc())
        )
        rows = r.all()
        if not rows:
            print("=== 无开仓 ===")
            return

        print(f"=== 当前开仓 {len(rows)} 笔 ===\n")
        by_ex: dict[str, int] = {}
        stock_open: list[str] = []
        for p, t in rows:
            cfg = (t.config or {}) if t else {}
            if cfg.get("is_testnet"):
                continue
            ex = p.exchange.value
            by_ex[ex] = by_ex.get(ex, 0) + 1
            is_crypto = await is_crypto_symbol(p.symbol)
            if not is_crypto:
                stock_open.append(f"{ex}:{p.symbol}")
            entry = float(p.entry_price or 0)
            cur = float(p.current_price or 0)
            sl = float(p.stop_loss_price or 0)
            tp = float(p.take_profit_price or 0)
            upnl = float(p.unrealized_pnl or 0)
            lev = p.leverage or 1
            side = p.side or "?"
            amt = float(p.amount or 0)
            pnl_pct = (cur - entry) / entry * 100 if entry > 0 else 0
            if side == "short":
                pnl_pct = -pnl_pct
            sl_pct = abs((sl - entry) / entry * 100) if entry > 0 and sl > 0 else 0
            tp_pct = abs((tp - entry) / entry * 100) if entry > 0 and tp > 0 else 0
            crypto_flag = "✓CRYPTO" if is_crypto else "✗STOCK"
            opened = p.opened_at.strftime("%m-%d %H:%M") if p.opened_at else "?"
            print(
                f"  {ex:<7} {p.symbol:<24} {side:<5} lev={lev}x "
                f"entry={entry:.6f} cur={cur:.6f} "
                f"pnl={upnl:+.4f}({pnl_pct:+.2f}%) "
                f"SL={sl:.6f}({sl_pct:.2f}%) TP={tp:.6f}({tp_pct:.2f}%) "
                f"amt={amt:.6f} {crypto_flag} {opened}"
            )

        print(f"\n--- 交易所分布 ---")
        for ex, n in sorted(by_ex.items()):
            print(f"  {ex}: {n} 笔")

        if stock_open:
            print(f"\n!!! 仍有股票开仓: {stock_open}")
        else:
            print("\n✓ 所有开仓均为加密币(无股票)")


if __name__ == "__main__":
    asyncio.run(main())
