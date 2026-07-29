"""验证两个实盘交易员已自动恢复 running。"""
import asyncio
import httpx
from common.security import create_access_token

USER_ID = "d2ace74d-9485-48f0-94f3-a5b8a2546852"
TENANT_ID = "288d9d30-affb-48e9-9763-348fe83d40bb"

async def main():
    token = create_access_token(USER_ID, TENANT_ID, "super_admin")
    async with httpx.AsyncClient(base_url="http://localhost:8000",
                                  headers={"Authorization": f"Bearer {token}"}, timeout=30) as c:
        r = await c.get("/api/v1/traders")
        live = [t for t in r.json() if t.get("testnet") is False]
        print(f"实盘交易员数: {len(live)}")
        for t in live:
            print(f"  - {t['name']} | {t['exchange']} {t['trade_type']} | status={t['status']} testnet={t['testnet']}")

asyncio.run(main())
