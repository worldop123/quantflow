"""正确测试密码校验(避免 shell 转义问题)。"""
from common.security import verify_password, hash_password
from common.db import AsyncSessionLocal
from sqlalchemy import select, text
from common.models import User
import asyncio


HASH_FROM_DB = "$2b$12$uu8.xx2ySW5C8a9MGcGwfuz/np7SQGjshNoXPkzpYnxN48oLT4k76"
PASSWORD = "TestAdmin123!"


async def main():
    # 1. 直接验证 DB 中的哈希
    print(f"1. 验证 DB 哈希 vs 明文密码:")
    try:
        ok = verify_password(PASSWORD, HASH_FROM_DB)
        print(f"   verify_password('{PASSWORD}', db_hash) = {ok}")
    except Exception as e:
        print(f"   异常: {e}")

    # 2. 生成新哈希再验证
    print(f"\n2. 生成新哈希并验证:")
    new_hash = hash_password(PASSWORD)
    print(f"   new_hash = {new_hash}")
    ok = verify_password(PASSWORD, new_hash)
    print(f"   verify_password('{PASSWORD}', new_hash) = {ok}")

    # 3. 从 DB 实际查询用户并验证
    print(f"\n3. 从 DB 查询用户(bypass_rls)并验证:")
    async with AsyncSessionLocal() as session:
        await session.execute(text("SET LOCAL row_security = off;"))
        result = await session.execute(
            select(User).where(User.email == "debug-nfqoe1@test.com")
        )
        user = result.scalar_one_or_none()
        if user is None:
            print("   用户未找到!")
        else:
            print(f"   user.email = {user.email}")
            print(f"   user.hashed_password = {user.hashed_password}")
            print(f"   user.is_active = {user.is_active}")
            try:
                ok = verify_password(PASSWORD, user.hashed_password)
                print(f"   verify_password = {ok}")
            except Exception as e:
                print(f"   验证异常: {e}")
            print(f"   password type: {type(user.hashed_password)}")
            print(f"   password repr: {repr(user.hashed_password)}")


if __name__ == "__main__":
    asyncio.run(main())
