"""升级杠杆到 20x，加速盈利。保证金不变，盈亏翻倍。"""
import asyncio
from common.db import AsyncSessionLocal
from common.models import Trader, ApiKey
from sqlalchemy import select, update


async def main():
    async with AsyncSessionLocal() as session:
        q = (
            select(Trader, ApiKey.exchange)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Trader.status == "running")
        )
        rows = (await session.execute(q)).all()
        for t, ex in rows:
            cfg = dict(t.config or {})
            old_lev = cfg.get("leverage")
            cfg["leverage"] = 20  # 10x → 20x
            cfg["stop_loss_pct"] = 0.4
            cfg["min_stop_loss_pct"] = 0.004
            cfg["micro_profit_threshold_pct"] = 0.005
            cfg["take_profit_pct"] = 1.5
            cfg["position_size_pct"] = 0.15
            cfg["max_concurrent_positions_per_trader"] = 4
            cfg["exclude_non_crypto"] = True
            await session.execute(update(Trader).where(Trader.id == t.id).values(config=cfg))
            print(f"✅ {t.name} | {ex.value} | leverage: {old_lev}→20x | TP=0.5% SL=0.4%")
        await session.commit()
        print("\n杠杆已升级！新仓位将使用 20x（盈亏翻倍，保证金不变）")
        print("现有 5x/10x 持仓不受影响，新开仓使用 20x")


asyncio.run(main())
