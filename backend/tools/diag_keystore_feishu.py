"""检查 KeyStore 中飞书/Telegram 的完整配置(脱敏)。"""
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

    # 打印所有 entries(脱敏)
    print("=" * 80)
    print("KeyStore 全量条目(脱敏)")
    print("=" * 80)
    entries = getattr(ks, "_entries", {}) or {}
    print(f"总条目数: {len(entries)}")
    print()

    # 按 category 分组
    by_cat: dict[str, list] = {}
    for key, entry in entries.items():
        cat = entry.get("category", "unknown") if isinstance(entry, dict) else "unknown"
        by_cat.setdefault(cat, []).append((key, entry))

    for cat in sorted(by_cat.keys()):
        print(f"\n[{cat}] ({len(by_cat[cat])} 项)")
        for key, entry in by_cat[cat]:
            if isinstance(entry, dict):
                val = entry.get("value", "")
                # 脱敏:只显示前4后4
                if val and len(str(val)) > 12:
                    masked = str(val)[:4] + "..." + str(val)[-4:]
                else:
                    masked = val
                label = entry.get("label", "")
                print(f"  - {key}: {masked}  (label={label})")
            else:
                print(f"  - {key}: {entry}")

    # 飞书专项
    print("\n" + "=" * 80)
    print("飞书专项检查")
    print("=" * 80)
    feishu_keys = [k for k in entries.keys() if "feishu" in k.lower() or "lark" in k.lower()]
    for k in feishu_keys:
        print(f"  - {k}")

    # Telegram 专项
    print("\nTelegram 专项检查")
    tg_keys = [k for k in entries.keys() if "telegram" in k.lower()]
    for k in tg_keys:
        print(f"  - {k}")

    # 同步后 settings 真实值
    print("\n" + "=" * 80)
    print("sync_to_settings 后真实值")
    print("=" * 80)
    ks.sync_to_settings()
    from common.config import settings
    print(f"feishu_app_id: {settings.feishu_app_id or 'EMPTY'}")
    print(f"feishu_app_secret: {'SET' if settings.feishu_app_secret else 'EMPTY'}")
    print(f"feishu_verification_token: {'SET' if settings.feishu_verification_token else 'EMPTY'}")
    print(f"feishu_encrypt_key: {'SET' if settings.feishu_encrypt_key else 'EMPTY'}")
    print(f"feishu_bot_webhook: {(settings.feishu_bot_webhook or '')[:60]}")
    print(f"telegram_bot_token: {'SET' if settings.telegram_bot_token else 'EMPTY'}")
    print(f"telegram_chat_id: {settings.telegram_chat_id or 'EMPTY'}")


if __name__ == "__main__":
    asyncio.run(main())
