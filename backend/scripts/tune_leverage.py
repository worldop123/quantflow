"""将实盘交易员杠杆从 5x 提升到 10x,加速盈利积累。

2026-07-28 分析:
- 当前 5x 杠杆,每笔 2% micro_profit = $0.30,1.5% SL = -$0.22
- 回本 -0.89 USDT 需 ~3 笔盈利(约 20 分钟)
- 到 +200 USDT 需 ~667 笔盈利(约 67 小时)→ 太慢
- 提升到 10x:每笔 2% = $0.60,1.5% SL = -$0.45
- 盈亏比不变(1.33:1),但绝对盈利翻倍
- 回本 -0.89 需 ~2 笔(约 12 分钟)
- 到 +200 需 ~334 笔(约 34 小时)→ 时间减半

安全性:
- 10x 时保证金率 = 10%,远高于 5% 紧急平仓线
- SL 1.5% 在 local_stop_monitor 2s 轮询中触发,远在 5% 保证金线之前
- 即使 SL 失效,5% 保证金线 = ~5% 价格下跌才触发紧急平仓,有双重保护
- 4 仓并发 × 10x × 15% = 60% 资金使用率,合理(非全仓)
"""
from __future__ import annotations

import asyncio

from sqlalchemy import select, update

from common.db import AsyncSessionLocal
from common.models import ApiKey, Trader

UNSET = "<<unset>>"


async def main() -> None:
    async with AsyncSessionLocal() as session:
        q = (
            select(Trader, ApiKey.exchange)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Trader.status == "running")
        )
        rows = (await session.execute(q)).all()

        updated = 0
        for t, ex in rows:
            cfg = dict(t.config or {})
            old_lev = cfg.get("leverage")
            cfg["leverage"] = 10  # 5x → 10x
            # 确认其他参数
            cfg["micro_profit_threshold_pct"] = 0.02
            cfg["take_profit_pct"] = 4.0
            cfg["stop_loss_pct"] = 1.5
            cfg["position_size_pct"] = 0.15
            cfg["max_concurrent_positions_per_trader"] = 4
            cfg["exclude_non_crypto"] = True

            stmt = update(Trader).where(Trader.id == t.id).values(config=cfg)
            await session.execute(stmt)
            updated += 1
            print(
                f"✅ {t.name} | {ex.value} | "
                f"leverage: {old_lev} → 10"
            )

        await session.commit()
        print(f"\n共更新 {updated} 个交易员")
        print("新参数: leverage=10x, micro_profit=2%, TP=4%, SL=1.5%")
        print("每笔盈利: 2% × $30(10x) = $0.60")
        print("每笔亏损: 1.5% × $30(10x) = -$0.45")
        print("保证金率: 10%(高于 5% 紧急平仓线)")


if __name__ == "__main__":
    asyncio.run(main())
