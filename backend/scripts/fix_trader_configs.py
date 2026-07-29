"""更新实盘 trader 配置:统一 SL=0.4%, TP=0.8%, leverage=20x, position_size=15%。"""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus


async def main() -> None:
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Trader).where(
                Trader.status == TraderStatus.running,
            )
        )
        traders = r.scalars().all()
        if not traders:
            print("=== 无运行中的 trader ===")
            return

        print(f"=== 更新 {len(traders)} 个运行中 trader 的配置 ===\n")
        for t in traders:
            cfg = dict(t.config or {})
            if cfg.get("is_testnet"):
                continue

            old_lev = cfg.get("leverage", "?")
            old_sl = cfg.get("min_stop_loss_pct", "?")
            old_tp = cfg.get("micro_profit_threshold_pct", "?")
            old_pct = cfg.get("position_size_pct", "?")

            # 统一参数
            cfg["leverage"] = 20
            cfg["min_stop_loss_pct"] = 0.004  # 0.4%
            cfg["micro_profit_threshold_pct"] = 0.008  # 0.8%
            cfg["position_size_pct"] = 0.15  # 15%
            cfg["max_concurrent_positions"] = 6

            t.config = cfg
            changes = []
            if old_lev != 20:
                changes.append(f"leverage: {old_lev} -> 20")
            if old_sl != 0.004:
                changes.append(f"SL: {old_sl} -> 0.004")
            if old_tp != 0.008:
                changes.append(f"TP: {old_tp} -> 0.008")
            if old_pct != 0.15:
                changes.append(f"pos_pct: {old_pct} -> 0.15")

            if changes:
                print(f"  {t.name} ({t.exchange.value}): {', '.join(changes)}")
            else:
                print(f"  {t.name} ({t.exchange.value}): 无需修改")

        await s.commit()
        print("\n✓ trader 配置已更新")


if __name__ == "__main__":
    asyncio.run(main())
