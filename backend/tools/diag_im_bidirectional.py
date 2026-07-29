"""IM 双向通信诊断 + 测试脚本(修正版)。

只检查 config.py 里真实存在的字段。
"""
from __future__ import annotations

import asyncio
import sys
import traceback
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

FEISHU_TARGET_GROUP = "oc_0d04627fcc84f81099d3539d9b859710"


async def check_config() -> dict:
    """检查配置项(只读真实存在的字段)。"""
    from admin.key_store import KeyStore
    from common.config import settings

    ks = KeyStore.get_instance()
    try:
        await ks.load_from_redis()
        ks.sync_to_settings()
    except Exception as e:
        print(f"  ⚠️ KeyStore 加载失败: {e}")

    # 飞书:只有 app_id/app_secret/verification_token/encrypt_key/bot_webhook
    feishu = {
        "app_id": bool(settings.feishu_app_id),
        "app_id_prefix": (settings.feishu_app_id or "")[:12] + "..." if settings.feishu_app_id else "EMPTY",
        "app_secret": "SET" if settings.feishu_app_secret else "EMPTY",
        "verification_token": "SET" if settings.feishu_verification_token else "EMPTY",
        "encrypt_key": "SET" if settings.feishu_encrypt_key else "EMPTY",
        "bot_webhook": "SET" if getattr(settings, "feishu_bot_webhook", "") else "EMPTY",
        "bot_webhook_prefix": (getattr(settings, "feishu_bot_webhook", "") or "")[:40] + "..." if getattr(settings, "feishu_bot_webhook", "") else "EMPTY",
    }
    telegram = {
        "enabled": settings.telegram_enabled,
        "bot_token": bool(settings.telegram_bot_token),
        "bot_token_tail": (settings.telegram_bot_token or "")[-12:] if settings.telegram_bot_token else "EMPTY",
        "chat_id": settings.telegram_chat_id or "EMPTY",
        "group_id": getattr(settings, "telegram_group_id", "") or "EMPTY",
        "webhook_url": getattr(settings, "telegram_webhook_url", "") or "EMPTY",
        "poll_mode": getattr(settings, "telegram_poll_mode", False),
        "secret_token": "SET" if getattr(settings, "telegram_secret_token", "") else "EMPTY",
    }
    return {"feishu": feishu, "telegram": telegram}


async def test_feishu_outbound_via_app(group_id: str) -> dict:
    """飞书出站方式1:自建应用 send_message 发到 oc_ 群(需 bot 在群里)。"""
    from feishu.bot_client import FeishuBotClient
    bot = FeishuBotClient.get_instance()
    if not bot.app_configured:
        return {"ok": False, "reason": "feishu app not configured (app_id/app_secret missing)"}

    test_msg = {
        "text": (
            "🔧 QuantFlow IM 双向通信测试\n\n"
            "这是来自后端的出站消息(自建应用 send_message 到 chat_id)。\n\n"
            "请在本群回复任意文字,后端将通过事件订阅接收并响应(若已配置回调 URL)。\n"
            "可用指令:菜单 / 持仓 / 状态"
        )
    }
    try:
        ok = await bot.send_message(group_id, "text", test_msg)
        return {"ok": ok, "method": "send_message via app", "group_id": group_id}
    except Exception as e:
        return {"ok": False, "error": str(e), "traceback": traceback.format_exc()[:500]}


async def test_feishu_outbound_via_webhook() -> dict:
    """飞书出站方式2:群机器人 incoming webhook(只能发到绑定群)。"""
    from feishu.bot_client import FeishuBotClient
    bot = FeishuBotClient.get_instance()
    if not bot.webhook_configured:
        return {"ok": False, "reason": "feishu bot_webhook not configured"}

    test_body = {
        "msg_type": "text",
        "content": {"text": "🔧 QuantFlow 测试(webhook 通道)\n\n请回复任意文字测试入站。"},
    }
    try:
        ok = await bot.send_via_webhook(test_body)
        return {"ok": ok, "method": "send_via_webhook"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def test_telegram_outbound(chat_id: str) -> dict:
    """Telegram 出站:send_message 到 chat_id。"""
    from telegram.bot_client import TelegramBotClient
    bot = TelegramBotClient.get_instance()
    if not bot.available:
        return {"ok": False, "reason": "telegram bot token not configured or disabled"}

    test_text = (
        "🔧 *QuantFlow IM 双向通信测试*\n\n"
        "这是来自后端的出站消息。\n\n"
        "请回复任意文字,后端将通过长轮询接收并响应。\n"
        "可用指令:`/menu` `/positions` `/status`"
    )
    try:
        ok = await bot.send_message(chat_id, test_text)
        return {"ok": ok, "method": "send_message", "chat_id": chat_id}
    except Exception as e:
        return {"ok": False, "error": str(e), "traceback": traceback.format_exc()[:500]}


async def test_telegram_poll_start() -> dict:
    """启动 Telegram 长轮询,接收用户消息。"""
    from telegram.bot_client import TelegramBotClient
    bot = TelegramBotClient.get_instance()
    if not bot.available:
        return {"ok": False, "reason": "telegram bot token not configured"}

    await bot.delete_webhook()
    await bot.start_poll_loop()
    return {"ok": True, "poll_running": bot.poll_running}


async def test_telegram_poll_status() -> dict:
    """查询 Telegram poll 状态 + webhook 信息。"""
    from telegram.bot_client import TelegramBotClient
    bot = TelegramBotClient.get_instance()
    webhook_info = await bot.get_webhook_info()
    return {
        "available": bot.available,
        "poll_running": bot.poll_running,
        "webhook_info": webhook_info or {},
    }


async def main():
    print("=" * 80)
    print("IM 双向通信诊断 + 测试")
    print("=" * 80)

    print("\n[1/6] 检查配置...")
    try:
        config = await check_config()
        print("  飞书配置:")
        for k, v in config["feishu"].items():
            print(f"    {k}: {v}")
        print("  Telegram 配置:")
        for k, v in config["telegram"].items():
            print(f"    {k}: {v}")
    except Exception as e:
        print(f"  ❌ 配置检查失败: {e}")
        traceback.print_exc()
        return

    print("\n[2/6] 飞书出站测试(方式1:自建应用 send_message 到 oc_ 群)...")
    try:
        result = await test_feishu_outbound_via_app(FEISHU_TARGET_GROUP)
        mark = "✅" if result.get("ok") else "❌"
        print(f"  {mark} 结果: {result}")
    except Exception as e:
        print(f"  ❌ 异常: {e}")
        traceback.print_exc()

    print("\n[3/6] 飞书出站测试(方式2:群机器人 webhook)...")
    try:
        result = await test_feishu_outbound_via_webhook()
        mark = "✅" if result.get("ok") else "❌"
        print(f"  {mark} 结果: {result}")
    except Exception as e:
        print(f"  ❌ 异常: {e}")
        traceback.print_exc()

    print("\n[4/6] Telegram 出站测试...")
    tg_chat = config["telegram"]["chat_id"]
    if tg_chat and tg_chat != "EMPTY":
        try:
            result = await test_telegram_outbound(tg_chat)
            mark = "✅" if result.get("ok") else "❌"
            print(f"  {mark} 结果: {result}")
        except Exception as e:
            print(f"  ❌ 异常: {e}")
            traceback.print_exc()
    else:
        print("  ⚠️ 跳过:telegram_chat_id 未配置")

    print("\n[5/6] Telegram 入站(启动长轮询模式)...")
    try:
        result = await test_telegram_poll_start()
        mark = "✅" if result.get("ok") else "❌"
        print(f"  {mark} 结果: {result}")
        if result.get("ok"):
            print("  📡 长轮询已启动,请在 Telegram 客户端发送消息测试")
    except Exception as e:
        print(f"  ❌ 异常: {e}")
        traceback.print_exc()

    print("\n[6/6] Telegram poll 状态...")
    try:
        result = await test_telegram_poll_status()
        print(f"  poll_running: {result.get('poll_running')}")
        wi = result.get("webhook_info") or {}
        if wi:
            print(f"  webhook url: {wi.get('url', '')}")
            print(f"  webhook pending_update_count: {wi.get('pending_update_count', 0)}")
            last_err = wi.get('last_error_message', '')
            if last_err:
                print(f"  webhook last_error: {last_err}")
    except Exception as e:
        print(f"  ❌ 异常: {e}")
        traceback.print_exc()

    print("\n" + "=" * 80)
    print("飞书入站指南(需公网回调 URL):")
    print(f"  1. 飞书开放平台 → 事件订阅 → 请求地址:")
    print(f"     https://<your-domain>/api/v1/feishu/webhook")
    print(f"  2. Verification Token: {config['feishu']['verification_token']}")
    print(f"  3. Encrypt Key: {config['feishu']['encrypt_key']}")
    print(f"  4. 订阅事件: im.message.receive_v1")
    print(f"  5. 群里把机器人加为成员")
    print(f"  6. 权限: im:message:send_v1(发消息) + im:message(收消息)")
    print("=" * 80)


if __name__ == "__main__":
    asyncio.run(main())
