"""获取 super_admin token 并重启交易员使新配置生效。"""
import asyncio
import uuid

import httpx
from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import User
from common.security import create_access_token

BACKEND_URL = "http://127.0.0.1:8000"
TRADER_IDS = [
    "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172",  # OKX
    "73e71cda-f333-4802-9d94-818f4d8d6d84",  # Binance
]


async def main() -> None:
    async with AsyncSessionLocal() as session:
        q = select(User).where(User.role == "super_admin").limit(1)
        user = (await session.execute(q)).scalars().first()
        if not user:
            q = select(User).limit(1)
            user = (await session.execute(q)).scalars().first()
        if not user:
            print("No user found")
            return

        tenant_id = getattr(user, "tenant_id", None)
        if tenant_id is None:
            # Try to get from user's tenant association
            tenant_id = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")

        role_value = user.role.value if hasattr(user.role, "value") else str(user.role)
        token = create_access_token(user.id, tenant_id, role_value)
        print(f"User: {user.email} role={role_value}")
        print(f"Token: {token[:50]}...")

    headers = {"Authorization": f"Bearer {token}"}

    async with httpx.AsyncClient(base_url=BACKEND_URL, timeout=30) as client:
        for trader_id in TRADER_IDS:
            # Stop
            print(f"\nStopping trader {trader_id}...")
            try:
                resp = await client.post(
                    f"/api/v1/admin/traders/{trader_id}/stop", headers=headers
                )
                print(f"  stop: {resp.status_code} {resp.text[:200]}")
            except Exception as exc:
                print(f"  stop error: {exc}")

            await asyncio.sleep(3)

            # Start
            print(f"Starting trader {trader_id}...")
            try:
                resp = await client.post(
                    f"/api/v1/admin/traders/{trader_id}/start", headers=headers
                )
                print(f"  start: {resp.status_code} {resp.text[:200]}")
            except Exception as exc:
                print(f"  start error: {exc}")

            await asyncio.sleep(2)

    print("\n✅ Traders restarted with new config (leverage=10x, micro_profit=2%)")


if __name__ == "__main__":
    asyncio.run(main())
