"""更新实盘交易员配置:显式设置微利止盈阈值 + 最大并发持仓。

2026-07-28 重大修复:
- micro_profit_threshold_pct 此前为 None(用策略默认 3%),现显式设为 0.03,
  确保与策略代码一致,防止未来默认值变动导致微利被过早扫出。
- max_concurrent_positions_per_trader 设为 4,防止小资金(20 USDT)过度分散,
  集中火力在高置信度信号上,避免保证金耗尽。

配合 trend_strategy.py 死叉逻辑修复(盈利时不止损),盈亏比从 0.1%:1.5%
提升至 3~4%:1.5% = 1:2~1:2.67,盈亏平衡胜率从 94% 降至 27%。
"""
from __future__ import annotations

import asyncio

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Trader


async def main() -> None:
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Trader)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(
                ApiKey.is_testnet.is_(False),
                Trader.status == "running",
            )
        )
        traders = result.scalars().all()

        for trader in traders:
            cfg = dict(trader.config or {})
            changed = False

            # 显式设置微利止盈阈值 = 3%(盈亏比 2:1,配合 1.5% 止损)
            if cfg.get("micro_profit_threshold_pct") != 0.03:
                cfg["micro_profit_threshold_pct"] = 0.03
                changed = True
                print(
                    f"  {trader.exchange.value} {trader.name}: "
                    f"设置 micro_profit_threshold_pct=0.03"
                )

            # 最大并发持仓 = 4(20 USDT 资金,4 仓 × 15% × 5x = 150% 名义敞口)
            if cfg.get("max_concurrent_positions_per_trader") != 4:
                cfg["max_concurrent_positions_per_trader"] = 4
                changed = True
                print(
                    f"  {trader.exchange.value} {trader.name}: "
                    f"设置 max_concurrent_positions_per_trader=4"
                )

            if changed:
                trader.config = cfg
                await session.commit()
                print(f"  -> 已更新")
            else:
                print(
                    f"  {trader.exchange.value} {trader.name}: "
                    f"配置已正确,无需更新"
                )


if __name__ == "__main__":
    asyncio.run(main())
