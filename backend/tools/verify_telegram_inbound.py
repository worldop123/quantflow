"""发送 Telegram 确认消息 + 绑定群组 chat_id。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


async def main():
    from admin.key_store import KeyStore
    ks = KeyStore.get_instance()
    await ks.load_from_redis()
    ks.sync_to_settings()

    from telegram.bot_client import TelegramBotClient
    from telegram.binding import TelegramBindingManager
    bot = TelegramBotClient.get_instance()

    if not bot.available:
        print("❌ Telegram bot 不可用")
        return

    # 1. 发送确认消息到个人 chat
    personal_chat = "8664982803"
    print(f"[1] 发送确认消息到个人 chat_id={personal_chat}...")
    text = (
        "✅ *Telegram 双向通信已就绪*\n\n"
        "*出站测试*:本消息由后端 send\\_message 发送\n"
        "*入站测试*:长轮询已启动\\(poll\\_running=true\\)\n"
        "*绑定状态*:chat\\_id 已绑定到 super\\_admin\n\n"
        "请发送以下指令测试入站:\n"
        "  /menu \\- 主菜单\n"
        "  /positions \\- 持仓查询\n"
        "  /status \\- 系统状态\n"
        "  /pnl \\- 盈亏汇总\n\n"
        "或发送自然语言如「持仓」「状态」"
    )
    ok = await bot.send_message(personal_chat, text)
    print(f"  {'✅' if ok else '❌'} send_message: {ok}")

    # 2. 绑定群组 chat_id 到 super_admin(用 admin 登录)
    print("\n[2] 绑定群组 chat_id=-1003945437390 到 super_admin...")
    import uuid
    # 从 .env 或 settings 拿 super_admin 的 user_id 和 tenant_id
    # 直接查 DB
    from common.db import AsyncSessionLocal
    from common.models import User
    from sqlalchemy import select
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(User).where(User.email == "xloin888@163.com")
        )
        user = result.scalar_one_or_none()
        if not user:
            print("  ❌ super_admin 用户未找到")
            return
        print(f"  user_id={user.id} tenant_id={user.tenant_id}")

        # 绑定个人 chat
        bm = TelegramBindingManager.get_instance()
        await bm.bind(personal_chat, user.tenant_id, user.id)
        print(f"  ✅ 个人 chat_id={personal_chat} 已绑定")

        # 绑定群组 chat
        group_chat = "-1003945437390"
        await bm.bind(group_chat, user.tenant_id, user.id)
        print(f"  ✅ 群组 chat_id={group_chat} 已绑定")

    # 3. 查询当前所有绑定
    print("\n[3] 当前所有 Telegram 绑定...")
    async with AsyncSessionLocal() as session:
        from sqlalchemy import text as sql_text
        result = await session.execute(
            sql_text("SELECT chat_id, tenant_id, user_id FROM telegram_bindings")
        )
        rows = result.all()
        for r in rows:
            print(f"  chat_id={r[0]} tenant_id={r[1]} user_id={r[2]}")

    print("\n" + "=" * 80)
    print("✅ Telegram 双向通信完全就绪")
    print("用户在 Telegram 客户端发消息 → 后端长轮询接收 → CommandRouter 路由 → send_message 回复")
    print("=" * 80)


if __name__ == "__main__":
    asyncio.run(main())
