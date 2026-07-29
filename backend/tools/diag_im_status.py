"""检查 Telegram poll 状态 + 最近处理的 update。"""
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
    bot = TelegramBotClient.get_instance()

    print("=" * 80)
    print("Telegram poll 实时状态")
    print("=" * 80)
    print(f"available: {bot.available}")
    print(f"poll_running: {bot.poll_running}")

    # 查 webhook info
    wi = await bot.get_webhook_info()
    print(f"\nwebhook_info: {wi}")

    # 主动 getUpdates 一次(不消费,offset=None)
    print("\n主动 getUpdates 探测(不消费,timeout=3s):")
    try:
        updates = await bot.get_updates(timeout=3)
        print(f"  收到 {len(updates)} 条 update")
        for i, upd in enumerate(updates, 1):
            print(f"  [{i}] update_id={upd.get('update_id')}")
            if "message" in upd:
                msg = upd["message"]
                chat = msg.get("chat", {})
                print(f"      message: chat_id={chat.get('id')} from={msg.get('from', {}).get('username', '?')}")
                print(f"      text: {msg.get('text', '')[:100]}")
            elif "callback_query" in upd:
                cq = upd["callback_query"]
                print(f"      callback_query: data={cq.get('data')}")
    except Exception as e:
        print(f"  ❌ 异常: {e}")

    print("\n" + "=" * 80)
    print("Telegram 双向通信状态判定")
    print("=" * 80)
    if bot.poll_running:
        print("✅ 长轮询正在运行,用户在 Telegram 客户端发送的任何消息都会被接收")
        print("✅ 收到消息后,CommandRouter 会处理并发送回复")
    else:
        print("❌ 长轮询未运行")


if __name__ == "__main__":
    asyncio.run(main())
