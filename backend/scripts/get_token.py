"""获取 admin token 用于调用 trader 重启 API。"""
import asyncio

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import User
from common.security import create_access_token


async def main() -> None:
    async with AsyncSessionLocal() as session:
        q = select(User).limit(5)
        users = (await session.execute(q)).scalars().all()
        for u in users:
            role = getattr(u, "role", "?")
            is_admin = getattr(u, "is_admin", "?")
            print(f"id={u.id} email={u.email} role={role} is_admin={is_admin}")
        if users:
            u = users[0]
            token = create_access_token({"sub": str(u.id)})
            print(f"TOKEN={token}")


if __name__ == "__main__":
    asyncio.run(main())
