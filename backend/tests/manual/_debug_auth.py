"""用 API 相同的 session 模式测试 authenticate。"""
import asyncio
from common.db import AsyncSessionLocal, get_db
from saas.auth_service import authenticate, login


async def main():
    email = "debug-nfqoe1@test.com"
    password = "TestAdmin123!"

    print(f"1. 用 AsyncSessionLocal 直接调 authenticate:")
    async with AsyncSessionLocal() as session:
        user = await authenticate(session, email, password)
        print(f"   authenticate result: {user}")
        if user:
            print(f"   user.email = {user.email} role = {user.role}")

    print(f"\n2. 用 get_db 依赖的 session 模式(模拟 API):")
    # get_db 是一个 async generator,逐个 yield session
    async for session in get_db():
        try:
            user = await authenticate(session, email, password)
            print(f"   authenticate result: {user}")
            if user:
                print(f"   user.email = {user.email} role = {user.role}")
        finally:
            await session.close()
        break  # 只取第一个 session

    print(f"\n3. 用 login 函数:")
    async with AsyncSessionLocal() as session:
        token = await login(session, email, password)
        print(f"   login result: {token}")


if __name__ == "__main__":
    asyncio.run(main())
