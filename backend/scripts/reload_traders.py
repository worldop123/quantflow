"""重启实盘交易员,使新配置(micro_profit=2%, leverage=10x)生效。

stop_trader(close_positions=False) 不会平仓,只是暂停决策循环。
start_trader 会重新从 DB 读取 config,创建新策略实例。

现有持仓继续由 local_stop_monitor 保护(TP/SL 不受影响)。
重启后新开仓将使用 10x 杠杆 + 2% 微利止盈。
"""
from __future__ import annotations

import asyncio

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Trader
from common.models import TraderStatus


async def main() -> None:
    from ai.trader_engine import get_trader_engine

    engine = get_trader_engine()

    async with AsyncSessionLocal() as session:
        q = (
            select(Trader, ApiKey.exchange)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Trader.status == TraderStatus.running)
        )
        rows = (await session.execute(q)).all()

        for t, ex in rows:
            print(f"停止 {t.name} ({ex.value}) id={t.id}...")
            try:
                await engine.stop_trader(t.id, close_positions=False)
                print(f"  ✅ 已停止")
            except Exception as exc:
                print(f"  ⚠️ 停止失败(可能未运行): {exc}")

        await asyncio.sleep(2)

        for t, ex in rows:
            print(f"启动 {t.name} ({ex.value}) id={t.id}...")
            try:
                await engine.start_trader(t.id)
                print(f"  ✅ 已启动(新配置已加载)")
            except Exception as exc:
                print(f"  ❌ 启动失败: {exc}")

        await asyncio.sleep(1)

        # 验证配置
        q2 = select(Trader).where(Trader.id.in_([t.id for t, _ in rows]))
        for t in (await session.execute(q2)).scalars():
            cfg = t.config or {}
            print(
                f"\n{t.name}: "
                f"leverage={cfg.get('leverage')} "
                f"micro_profit={cfg.get('micro_profit_threshold_pct')} "
                f"tp={cfg.get('take_profit_pct')} "
                f"sl={cfg.get('stop_loss_pct')} "
                f"status={t.status.value}"
            )


if __name__ == "__main__":
    asyncio.run(main())
