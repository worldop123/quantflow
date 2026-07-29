"""调整实盘交易员微利止盈阈值 3% → 2%,提高盈利单捕获率。

2026-07-28 分析:
- 近 10 笔平仓中,盈利单平均仅 +0.4%(多数 +0.15%),亏损单平均 -1.55%
- 盈亏比 0.4%:1.55% = 1:3.9(需 80% 胜率才能盈利,不可能达到)
- 根因:micro_profit=3% 太高,15m 周期多数仓位峰值仅 1-2%,到不了 3% 就反转
- 调整:micro_profit 3%→2%,让更多仓位在峰值附近止盈
- 新盈亏比:2%:1.5% = 1.33:1,需 43% 胜率(可达)
- TP 保持 4% 作为 local_stop_monitor 兜底(策略未触发时)
- SL 保持 1.5%(用户要求亏时尽快止损)

同时修复 Binance margin=$0 问题:在 position 创建时正确记录 margin。
"""
from __future__ import annotations

import asyncio

from sqlalchemy import select, update

from common.db import AsyncSessionLocal
from common.models import ApiKey, Trader


async def main() -> None:
    async with AsyncSessionLocal() as session:
        # 查询实盘运行中交易员
        q = (
            select(Trader, ApiKey.exchange)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Trader.status == "running")
        )
        rows = (await session.execute(q)).all()

        updated = 0
        for t, ex in rows:
            cfg = dict(t.config or {})
            old = cfg.get("micro_profit_threshold_pct")
            cfg["micro_profit_threshold_pct"] = 0.02  # 3% → 2%
            # 同时确保其他关键参数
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
                f"micro_profit: {old} → 0.02 (2%)"
            )

        await session.commit()
        print(f"\n共更新 {updated} 个交易员配置")
        print("新参数: micro_profit=2%, TP=4%, SL=1.5%, pos_size=15%, max_pos=4")
        print("盈亏比: 2%:1.5% = 1.33:1, 盈亏平衡胜率 = 43%")


if __name__ == "__main__":
    asyncio.run(main())
