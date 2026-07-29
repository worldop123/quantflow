"""KeyStore 恢复工具 / KeyStore Recovery Tool

用于在 Redis 数据丢失后恢复 IM 通知配置。
所有凭据通过环境变量读取，不得硬编码。

用法: python tools/restore_keystore.py
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, "/app")


def _get_env(key: str, default: str = "") -> str:
    """从环境变量读取凭据，不硬编码。"""
    val = os.environ.get(key, default)
    if not val:
        print(f"  ⚠️ 环境变量 {key} 未设置,跳过")
    return val


async def main() -> None:
    print("=" * 60)
    print("KeyStore 凭据恢复工具 (所有值来自环境变量)")
    print("=" * 60)

    # 从环境变量读取配置
    telegram_token = _get_env("TELEGRAM_BOT_TOKEN")
    telegram_user_id = _get_env("TELEGRAM_USER_ID")
    telegram_group_id = _get_env("TELEGRAM_GROUP_ID")

    feishu_app_id = _get_env("FEISHU_APP_ID")
    feishu_app_secret = _get_env("FEISHU_APP_SECRET")
    feishu_webhook_url = _get_env("FEISHU_WEBHOOK_URL")

    smtp_host = _get_env("SMTP_HOST", "smtp.163.com")
    smtp_port = _get_env("SMTP_PORT", "465")
    smtp_user = _get_env("SMTP_USER")
    smtp_password = _get_env("SMTP_PASSWORD")
    smtp_from_name = _get_env("SMTP_FROM_NAME", "QuantFlow")
    smtp_use_ssl = _get_env("SMTP_USE_SSL", "true")

    # ---- 1. 更新 .env ----
    print("\n--- 步骤 1: 更新 .env ---")
    env_paths = [
        Path("/app/.env"),
        Path(".env"),
        Path("backend/.env"),
    ]
    for env_path in env_paths:
        if not env_path.exists():
            continue
        content = env_path.read_text(encoding="utf-8")
        lines = content.splitlines()
        new_lines = []
        replacements = {}
        if telegram_token:
            replacements["TELEGRAM_BOT_TOKEN"] = telegram_token
        if telegram_user_id:
            replacements["TELEGRAM_USER_ID"] = telegram_user_id
        if telegram_group_id:
            replacements["TELEGRAM_GROUP_ID"] = telegram_group_id
        if feishu_app_id:
            replacements["FEISHU_APP_ID"] = feishu_app_id
        if feishu_app_secret:
            replacements["FEISHU_APP_SECRET"] = feishu_app_secret
        if feishu_webhook_url:
            replacements["FEISHU_WEBHOOK_URL"] = feishu_webhook_url
        if smtp_host:
            replacements["SMTP_HOST"] = smtp_host
        if smtp_port:
            replacements["SMTP_PORT"] = smtp_port
        if smtp_user:
            replacements["SMTP_USER"] = smtp_user
        if smtp_password:
            replacements["SMTP_PASSWORD"] = smtp_password
        if smtp_from_name:
            replacements["SMTP_FROM_NAME"] = smtp_from_name
        if smtp_use_ssl:
            replacements["SMTP_USE_SSL"] = smtp_use_ssl

        if not replacements:
            print(f"  ⚠️ 无凭据可写入: {env_path}")
            continue

        found_keys = set()
        for line in lines:
            if "=" in line:
                key = line.split("=", 1)[0].strip()
                if key in replacements:
                    new_lines.append(f"{key}={replacements[key]}")
                    found_keys.add(key)
                else:
                    new_lines.append(line)
            else:
                new_lines.append(line)
        for key, val in replacements.items():
            if key not in found_keys:
                new_lines.append(f"{key}={val}")
        env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        print(f"  ✅ 已更新: {env_path}")

    # ---- 2. 恢复 KeyStore 到 Redis ----
    print("\n--- 步骤 2: 恢复 KeyStore 到 Redis ---")
    try:
        from admin.key_store import KeyStore, KeyCategory
        from common.config import settings

        ks = KeyStore.get_instance()
        await ks.load_from_redis()

        keys_to_restore = []
        if telegram_token:
            keys_to_restore.extend([
                (KeyCategory.NOTIFIER, "telegram", "bot_token", telegram_token),
            ])
        if telegram_user_id:
            keys_to_restore.append(
                (KeyCategory.NOTIFIER, "telegram", "user_id", telegram_user_id)
            )
        if telegram_group_id:
            keys_to_restore.append(
                (KeyCategory.NOTIFIER, "telegram", "group_id", telegram_group_id)
            )
        if feishu_app_id:
            keys_to_restore.append(
                (KeyCategory.NOTIFIER, "feishu_app", "app_id", feishu_app_id)
            )
        if feishu_app_secret:
            keys_to_restore.append(
                (KeyCategory.NOTIFIER, "feishu_app", "app_secret", feishu_app_secret)
            )
        if feishu_webhook_url:
            keys_to_restore.append(
                (KeyCategory.NOTIFIER, "feishu_webhook", "webhook_url", feishu_webhook_url)
            )
        if smtp_host:
            keys_to_restore.extend([
                (KeyCategory.NOTIFIER, "smtp", "host", smtp_host),
                (KeyCategory.NOTIFIER, "smtp", "port", smtp_port),
            ])
        if smtp_user:
            keys_to_restore.append(
                (KeyCategory.NOTIFIER, "smtp", "user", smtp_user)
            )
        if smtp_password:
            keys_to_restore.append(
                (KeyCategory.NOTIFIER, "smtp", "password", smtp_password)
            )
        if smtp_from_name:
            keys_to_restore.append(
                (KeyCategory.NOTIFIER, "smtp", "from_name", smtp_from_name)
            )

        for category, provider, field, value in keys_to_restore:
            try:
                ks.set_key(category, provider, field, value, enabled=True)
                display_val = value[:25] + "..." if len(value) > 25 else value
                print(f"  ✅ {provider}:{field} = {display_val}")
            except Exception as e:
                print(f"  ❌ {provider}:{field} 失败: {e}")

        saved = await ks.save_to_redis()
        print(f"\n  KeyStore 保存到 Redis: {'✅' if saved else '❌'}")
        ks.sync_to_settings()
        print("  KeyStore → settings 同步完成")
    except ImportError:
        print("  ⚠️ 无法导入 KeyStore (需在后端环境运行)")
    except Exception as e:
        print(f"  ❌ KeyStore 恢复失败: {e}")

    print("\n" + "=" * 60)
    print("完成!")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
