"""更新现有持仓的止损线到 0.8%，并重启交易员应用新配置。"""
import asyncio
import httpx
from common.db import AsyncSessionLocal
from common.models import Position, Trader, ApiKey, PositionStatus, User
from sqlalchemy import select, update
from common.security import create_access_token


TRADER_IDS = [
    "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172",  # OKX
    "73e71cda-f333-4802-9d94-818f4d8d6d84",  # Binance
]
BACKEND_URL = "http://127.0.0.1:8000"


async def tighten_stops():
    """把现有开仓的 stop_loss 收紧到 0.8%。"""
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
            # 新止损：入场价 - 0.8%
            new_sl = ep * (1 - 0.008)
            old_sl = float(p.stop_loss_price or 0)
            # 只收紧，不放宽
            if old_sl <= 0 or new_sl > old_sl:
                await session.execute(
                    update(Position)
                    .where(Position.id == p.id)
                    .values(stop_loss_price=new_sl)
                )
                updated += 1
                print(f"  🔧 {ex.value} {p.symbol} SL: {old_sl:.6f} → {new_sl:.6f} (entry={ep:.6f})")
            else:
                print(f"  ✅ {ex.value} {p.symbol} SL 已足够紧: {old_sl:.6f} (skip)")
        await session.commit()
        print(f"\n共更新 {updated} 个持仓的止损线")


async def restart_traders():
    """通过 admin API 重启交易员。"""
    async with AsyncSessionLocal() as session:
        uq = select(User).where(User.role == "super_admin").limit(1)
        user = (await session.execute(uq)).scalars().first()
        if not user:
            uq = select(User).limit(1)
            user = (await session.execute(uq)).scalars().first()
        tenant_id = getattr(user, "tenant_id", None)
        role_value = user.role.value if hasattr(user.role, "value") else str(user.role)
        token = create_access_token(user.id, tenant_id, role_value)

    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=BACKEND_URL, timeout=30) as client:
        for trader_id in TRADER_IDS:
            print(f"\n重启 trader {trader_id}...")
            try:
                resp = await client.post(f"/api/v1/admin/traders/{trader_id}/stop", headers=headers)
                print(f"  stop: {resp.status_code}")
            except Exception as exc:
                print(f"  stop error: {exc}")
            await asyncio.sleep(3)
            try:
                resp = await client.post(f"/api/v1/admin/traders/{trader_id}/start", headers=headers)
                print(f"  start: {resp.status_code}")
            except Exception as exc:
                print(f"  start error: {exc}")
            await asyncio.sleep(2)


async def main():
    print("=" * 60)
    print("第一步：收紧现有持仓止损到 0.8%")
    print("=" * 60)
    await tighten_stops()
    print("\n" + "=" * 60)
    print("第二步：重启交易员应用新配置")
    print("=" * 60)
    await restart_traders()
    print("\n✅ 完成！新参数：TP=0.5% SL=0.8% 入场分离度=0.1%")


asyncio.run(main())
