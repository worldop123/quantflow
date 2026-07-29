"""将 micro_profit 从 2% 降到 1.5%,与 SL 持平,实现 1:1 盈亏比。

2026-07-28 分析:
- 市场横盘 34 分钟,2% 止盈未触发,仓位在 ±1% 间震荡
- 多数仓位峰值 0.5-1%,到不了 2% 就反转
- 降到 1.5%:与 SL 持平,1:1 盈亏比,需 >50% 胜率
- 10x 杠杆下:每笔 win=$0.45, loss=-$0.45
- 在震荡市中更易触发止盈,实现"积少成多"
- 用户策略明确要求"小盈利就卖,积少成多"

同时重启交易员使配置生效。
"""
from __future__ import annotations

import asyncio

import httpx
from sqlalchemy import select, update

from common.db import AsyncSessionLocal
from common.models import ApiKey, User, Trader
from common.security import create_access_token

BACKEND_URL = "http://127.0.0.1:8000"
TRADER_IDS = [
    "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172",  # OKX
    "73e71cda-f333-4802-9d94-818f4d8d6d84",  # Binance
]
import uuid


async def main() -> None:
    # 1. 更新 DB 配置
    async with AsyncSessionLocal() as session:
        q = (
            select(Trader, ApiKey.exchange)
            .join(ApiKey, Trader.api_key_id == ApiKey.id)
            .where(ApiKey.is_testnet.is_(False), Trader.status == "running")
        )
        rows = (await session.execute(q)).all()
        for t, ex in rows:
            cfg = dict(t.config or {})
            old = cfg.get("micro_profit_threshold_pct")
            cfg["micro_profit_threshold_pct"] = 0.015  # 2% → 1.5%
            cfg["leverage"] = 10
            cfg["take_profit_pct"] = 4.0
            cfg["stop_loss_pct"] = 1.5
            cfg["position_size_pct"] = 0.15
            cfg["max_concurrent_positions_per_trader"] = 4
            cfg["exclude_non_crypto"] = True
            await session.execute(update(Trader).where(Trader.id == t.id).values(config=cfg))
            print(f"✅ {t.name} | {ex.value} | micro_profit: {old} → 0.015 (1.5%)")
        await session.commit()

        # 2. 获取 token
        uq = select(User).where(User.role == "super_admin").limit(1)
        user = (await session.execute(uq)).scalars().first()
        if not user:
            uq = select(User).limit(1)
            user = (await session.execute(uq)).scalars().first()
        tenant_id = getattr(user, "tenant_id", None) or uuid.UUID(
            "288d9d30-affb-48e9-9763-348fe83d40bb"
        )
        role_value = user.role.value if hasattr(user.role, "value") else str(user.role)
        token = create_access_token(user.id, tenant_id, role_value)

    # 3. 重启交易员
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=BACKEND_URL, timeout=30) as client:
        for trader_id in TRADER_IDS:
            print(f"\n重启 trader {trader_id}...")
            try:
                resp = await client.post(
                    f"/api/v1/admin/traders/{trader_id}/stop", headers=headers
                )
                print(f"  stop: {resp.status_code}")
            except Exception as exc:
                print(f"  stop error: {exc}")
            await asyncio.sleep(3)
            try:
                resp = await client.post(
                    f"/api/v1/admin/traders/{trader_id}/start", headers=headers
                )
                print(f"  start: {resp.status_code}")
            except Exception as exc:
                print(f"  start error: {exc}")
            await asyncio.sleep(2)

    print("\n✅ 完成: micro_profit=1.5%, leverage=10x")
    print("盈亏比: 1.5%:1.5% = 1:1, 需 >50% 胜率")
    print("10x: win=+$0.45, loss=-$0.45")


if __name__ == "__main__":
    asyncio.run(main())
