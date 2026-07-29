"""检查飞书/Telegram 绑定记录。"""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from sqlalchemy import text


async def main():
    async with AsyncSessionLocal() as s:
        print("=== feishu_bindings ===")
        r = await s.execute(text("SELECT open_id, tenant_id, user_id FROM feishu_bindings"))
        rows = r.all()
        if rows:
            for row in rows:
                print(f"  open_id={row[0]}")
                print(f"  tenant_id={row[1]}")
                print(f"  user_id={row[2]}")
                print()
        else:
            print("  (no bindings)")

        print("\n=== telegram_bindings ===")
        r = await s.execute(text("SELECT chat_id, tenant_id, user_id FROM telegram_bindings"))
        rows = r.all()
        if rows:
            for row in rows:
                print(f"  chat_id={row[0]} tenant_id={row[1]} user_id={row[2]}")
        else:
            print("  (no bindings)")


asyncio.run(main())
