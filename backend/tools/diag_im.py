"""诊断飞书/Telegram 双向通信真实状态(在 cc-backend 容器内运行)。

用法: docker exec cc-backend python /app/tools/diag_im.py

输出:
1. KeyStore 加载后 settings 里的真实 token/配置
2. Telegram Bot API getMe 验证 token 有效性
3. Telegram sendMessage 到 chat_id 验证出站
4. Telegram getUpdates 验证入站轮询
5. 飞书 send_message 到群验证出站
6. 飞书长连接/webhook 状态
"""
from __future__ import annotations

import asyncio
import json
import sys
import os

# 确保 /app 在 path
sys.path.insert(0, "/app")


async def main() -> None:
    # 1. 加载 KeyStore
    print("=" * 60)
    print("步骤 1: 加载 KeyStore 并同步到 settings")
    print("=" * 60)
    try:
        from admin.key_store import KeyStore
        from common.config import settings

        ks = KeyStore.get_instance()
        await ks.load_from_redis()
        ks.sync_to_settings()
        print(f"  telegram_bot_token 长度: {len(settings.telegram_bot_token or '')}")
        print(f"  telegram_bot_token 前缀: {(settings.telegram_bot_token or '')[:20]}...")
        print(f"  telegram_chat_id: {settings.telegram_chat_id}")
        print(f"  feishu_app_id: {settings.feishu_app_id}")
        print(f"  feishu_app_secret 长度: {len(settings.feishu_app_secret or '')}")
        print(f"  feishu_webhook_url: {getattr(settings, 'feishu_webhook_url', 'N/A')}")
        print(f"  feishu_group_chat_id: {getattr(settings, 'feishu_group_chat_id', 'N/A')}")
    except Exception as e:
        print(f"  ❌ KeyStore 加载失败: {type(e).__name__}: {e}")
        return

    # 2. Telegram getMe 验证 token
    print()
    print("=" * 60)
    print("步骤 2: Telegram Bot API getMe 验证 token")
    print("=" * 60)
    import httpx

    token = settings.telegram_bot_token
    if not token:
        print("  ❌ telegram_bot_token 为空,无法测试")
    else:
        async with httpx.AsyncClient(timeout=10.0) as client:
            try:
                resp = await client.get(f"https://api.telegram.org/bot{token}/getMe")
                data = resp.json()
                print(f"  HTTP {resp.status_code}")
                print(f"  ok={data.get('ok')}")
                if data.get("ok"):
                    bot = data.get("result", {})
                    print(f"  ✅ bot username: @{bot.get('username')}")
                    print(f"  ✅ bot name: {bot.get('first_name')}")
                    print(f"  ✅ bot id: {bot.get('id')}")
                else:
                    print(f"  ❌ 错误: {data.get('description')}")
            except Exception as e:
                print(f"  ❌ 网络异常: {type(e).__name__}: {e}")

    # 3. Telegram sendMessage 验证出站
    print()
    print("=" * 60)
    print("步骤 3: Telegram sendMessage 出站测试")
    print("=" * 60)
    chat_id = settings.telegram_chat_id or "8664982803"
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            from datetime import datetime

            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": f"✅ QuantFlow Telegram 双向测试\n\n时间: {ts}\n\n请回复任意文字测试入站。",
                },
            )
            data = resp.json()
            print(f"  HTTP {resp.status_code} chat_id={chat_id}")
            print(f"  ok={data.get('ok')}")
            if data.get("ok"):
                print("  ✅ 出站成功!")
            else:
                print(f"  ❌ 错误: {data.get('description')}")
        except Exception as e:
            print(f"  ❌ 网络异常: {type(e).__name__}: {e}")

    # 4. Telegram getUpdates 验证入站
    print()
    print("=" * 60)
    print("步骤 4: Telegram getUpdates 入站探测(短超时)")
    print("=" * 60)
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            resp = await client.get(
                f"https://api.telegram.org/bot{token}/getUpdates",
                params={"timeout": 1, "limit": 5},
            )
            data = resp.json()
            print(f"  HTTP {resp.status_code}")
            print(f"  ok={data.get('ok')}")
            if data.get("ok"):
                updates = data.get("result", [])
                print(f"  📨 待处理 update 数: {len(updates)}")
                if updates:
                    for upd in updates[-3:]:
                        msg = upd.get("message", {})
                        print(
                            f"    - update_id={upd.get('update_id')} "
                            f"from={msg.get('from', {}).get('first_name')} "
                            f"text={msg.get('text', '')[:40]}"
                        )
                else:
                    print("  (无待处理 update,长轮询可能正在消费)")
        except Exception as e:
            print(f"  ❌ 网络异常: {type(e).__name__}: {e}")

    # 5. 飞书出站测试
    print()
    print("=" * 60)
    print("步骤 5: 飞书 send_message 出站测试")
    print("=" * 60)
    try:
        from feishu.bot_client import FeishuBotClient
        from datetime import datetime

        client = FeishuBotClient.get_instance()
        print(f"  app_configured: {client.app_configured}")
        print(f"  webhook_configured: {client.webhook_configured}")

        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        group = "oc_0d04627fcc84f81099d3539d9b859710"
        if client.app_configured:
            ok = await client.send_message(
                group,
                "text",
                {
                    "text": (
                        f"✅ QuantFlow 飞书双向测试\n\n"
                        f"时间: {ts}\n\n"
                        f"请回复任意文字测试入站。可用指令:菜单 / 持仓 / 状态"
                    )
                },
            )
            print(f"  send_message 到群 {group}: {'✅ OK' if ok else '❌ FAIL'}")
        else:
            print("  ⚠️ 飞书 app 未配置,跳过 send_message")
    except Exception as e:
        print(f"  ❌ 飞书出站异常: {type(e).__name__}: {e}")

    # 6. 飞书长连接状态
    print()
    print("=" * 60)
    print("步骤 6: 飞书长连接消费者状态")
    print("=" * 60)
    try:
        from feishu import longlink_consumer

        print(f"  _thread: {getattr(longlink_consumer, '_thread', 'N/A')}")
        print(f"  _started: {getattr(longlink_consumer, '_started', 'N/A')}")
        if hasattr(longlink_consumer, "_thread") and longlink_consumer._thread:
            print(f"  thread alive: {longlink_consumer._thread.is_alive()}")
    except Exception as e:
        print(f"  ❌ 长连接状态检查异常: {type(e).__name__}: {e}")

    print()
    print("=" * 60)
    print("诊断完成")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
