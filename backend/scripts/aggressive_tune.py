"""激进参数调整：降低TP/SL到0.5%/0.8%，提高入场门槛，加速盈利。"""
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
            old_tp = cfg.get("micro_profit_threshold_pct")
            old_sl = cfg.get("stop_loss_pct")
            # 激进参数：快速止盈止损
            cfg["micro_profit_threshold_pct"] = 0.005   # 0.5% 微利止盈（原 1.5%）
            cfg["stop_loss_pct"] = 0.8                    # 0.8% 止损（原 1.5%）
            cfg["min_stop_loss_pct"] = 0.008              # 0.8% 最小止损幅度
            cfg["take_profit_pct"] = 1.5                  # 1.5% 硬止盈（原 4%）
            cfg["leverage"] = 10
            cfg["position_size_pct"] = 0.15
            cfg["max_concurrent_positions_per_trader"] = 4
            cfg["exclude_non_crypto"] = True
            await session.execute(update(Trader).where(Trader.id == t.id).values(config=cfg))
            print(f"✅ {t.name} | {ex.value} | TP: {old_tp}→0.005(0.5%) SL: {old_sl}→0.8% min_sl=0.8% hard_tp=1.5%")
        await session.commit()
        print("\n DB 配置已更新，正在重启交易员...")


asyncio.run(main())
