"""极紧止损调整：SL 从 0.8% 降到 0.4%，更新 DB 配置和现有持仓。"""
import asyncio
from common.db import AsyncSessionLocal
from common.models import Trader, ApiKey, Position, PositionStatus
from sqlalchemy import select, update


async def main():
    # 1. 更新交易员配置
    async with AsyncSessionLocal() as session:
        q = (
            select(Trader, ApiKey.exchange)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Trader.status == "running")
        )
        rows = (await session.execute(q)).all()
        for t, ex in rows:
            cfg = dict(t.config or {})
            old_sl = cfg.get("stop_loss_pct")
            cfg["stop_loss_pct"] = 0.4
            cfg["min_stop_loss_pct"] = 0.004
            cfg["micro_profit_threshold_pct"] = 0.005
            cfg["take_profit_pct"] = 1.5
            cfg["leverage"] = 10
            cfg["position_size_pct"] = 0.15
            cfg["max_concurrent_positions_per_trader"] = 4
            cfg["exclude_non_crypto"] = True
            await session.execute(update(Trader).where(Trader.id == t.id).values(config=cfg))
            print(f"✅ {t.name} | {ex.value} | SL: {old_sl}→0.4% min_sl=0.4% TP=0.5%")
        await session.commit()

    # 2. 收紧现有持仓止损到 0.4%
    async with AsyncSessionLocal() as session:
        q = (
            select(Position, Trader.exchange)
            .join(Trader, Position.trader_id == Trader.id)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Position.status == PositionStatus.open)
        )
        rows = (await session.execute(q)).all()
        updated = 0
        for p, ex in rows:
            ep = float(p.entry_price or 0)
            if ep <= 0:
                continue
            new_sl = ep * (1 - 0.004)
            old_sl = float(p.stop_loss_price or 0)
            if old_sl <= 0 or new_sl > old_sl:
                await session.execute(
                    update(Position)
                    .where(Position.id == p.id)
                    .values(stop_loss_price=new_sl)
                )
                updated += 1
                print(f"  🔧 {ex.value} {p.symbol:18} SL: {old_sl:.6f} → {new_sl:.6f} (0.4%)")
            else:
                print(f"  ✅ {ex.value} {p.symbol:18} SL 已足够紧: {old_sl:.6f}")
        await session.commit()
        print(f"\n共更新 {updated} 个持仓止损到 0.4%")


asyncio.run(main())
