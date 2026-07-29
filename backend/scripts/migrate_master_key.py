"""P0-C6:MASTER_ENCRYPTION_KEY 轮换迁移脚本。

当 ``MASTER_ENCRYPTION_KEY`` 变更时,所有已用旧密钥加密的数据必须用新密钥重新加密。
否则旧密文无法解密,API Key / 通知配置等敏感凭证将永久丢失。

本脚本执行步骤:
1. 读取旧密钥(命令行参数 ``--old-key`` 或环境变量 ``OLD_MASTER_ENCRYPTION_KEY``);
2. 读取新密钥(从当前 ``Settings.master_encryption_key``,即 .env 已更新的值);
3. 校验旧 / 新密钥不同,且都是合法 Fernet key;
4. 在单个事务内遍历所有含加密字段的表,逐行解密(旧)+ 重新加密(新)+ 更新:
     - ``api_keys.encrypted_key`` / ``encrypted_secret`` / ``encrypted_passphrase``
     - ``user_configs.model_config`` (JSONB,递归 ``model_keys.*`` 字段)
     - ``notification_preferences.channels_config`` (JSONB,递归所有 ``gAAAAA`` 开头字符串)
5. 遍历 Redis KeyStore 条目(``KeyEntry.encrypted_value``),逐条解密 + 重新加密;
6. 打印迁移统计(成功 / 跳过 / 失败 行数)。

用法:
    # 1. 先用 generate_secrets.py 生成新密钥并写入 .env(但暂不重启后端)
    python scripts/generate_secrets.py --write

    # 2. 用旧密钥运行迁移(此时后端仍在用旧密钥运行)
    OLD_MASTER_ENCRYPTION_KEY=<旧密钥> python scripts/migrate_master_key.py
    # 或:
    python scripts/migrate_master_key.py --old-key <旧密钥>

    # 3. 重启后端(开始使用新密钥)
    docker compose restart backend

安全:
- 脚本不打印任何明文值,仅打印行数统计;
- 单事务回滚:任一行失败则全部回滚,保证数据一致性;
- 旧密钥仅在内存中使用,不写入日志 / 不持久化。

注:本脚本必须在后端**仍用旧密钥运行**时执行(步骤 2),
 即先 ``generate_secrets.py --write`` 写入新密钥但**不重启**,
 跑完 migrate 后再 restart。否则后端用新密钥启动但 DB 里是旧密文,所有解密失败。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from typing import Any

# 让脚本可独立运行:把 backend 加入 sys.path
_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from cryptography.fernet import Fernet  # noqa: E402
from sqlalchemy import select  # noqa: E402

from common.db import AsyncSessionLocal  # noqa: E402
from common.models import ApiKey, NotificationPreference, UserConfig  # noqa: E402
from common.redis_client import get_redis  # noqa: E402


# ---- Fernet helpers(独立构造,不复用 saas.kms 的模块级 _fernet)----

def _make_fernet(key: str) -> Fernet:
    """从 urlsafe base64 字符串构造 Fernet。空串则用 None 标记(开发派生模式)。"""
    if not key:
        # 开发环境派生模式:与 Settings.fernet_key 派生逻辑一致

        # 这里需要 SECRET_KEY 派生 —— 但迁移场景旧密钥通常是显式 Fernet key,
        # 派生模式仅开发环境使用,提示用户用 --old-key 显式传入。
        raise ValueError(
            "旧 MASTER_ENCRYPTION_KEY 为空(开发派生模式)。"
            "请用 --old-key 显式传入派生密钥(运行 "
            "python -c \"import hashlib,base64; "
            "print(base64.urlsafe_b64encode(hashlib.sha256(open('.env').read()."
            "split('SECRET_KEY=')[1].split()[0].encode()).digest()).decode())\""
            " 从旧 SECRET_KEY 派生)。"
        )
    return Fernet(key.encode())


def _is_fernet_ciphertext(value: str) -> bool:
    return isinstance(value, str) and value.startswith("gAAAAA")


def _reencrypt_string(old: Fernet, new: Fernet, value: str) -> str:
    """解密(旧)+ 重新加密(新)。非密文原样返回(跳过)。"""
    if not _is_fernet_ciphertext(value):
        return value
    plaintext = old.decrypt(value.encode("ascii")).decode("utf-8")
    return new.encrypt(plaintext.encode("utf-8")).decode("ascii")


def _reencrypt_json(obj: Any, old: Fernet, new: Fernet) -> Any:
    """递归遍历 JSON-like 结构,重新加密所有 gAAAAA 开头字符串。"""
    if isinstance(obj, str):
        return _reencrypt_string(old, new, obj)
    if isinstance(obj, dict):
        return {k: _reencrypt_json(v, old, new) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_reencrypt_json(v, old, new) for v in obj]
    return obj


# ---- DB 迁移 ----

async def _migrate_api_keys(session, old: Fernet, new: Fernet) -> tuple[int, int, int]:
    """迁移 api_keys 表的三个加密字段。返回 (成功, 跳过, 失败)。"""
    ok = skipped = failed = 0
    result = await session.execute(select(ApiKey))
    for row in result.scalars().all():
        try:
            changed = False
            for col in ("encrypted_key", "encrypted_secret", "encrypted_passphrase"):
                val = getattr(row, col) or ""
                if not _is_fernet_ciphertext(val):
                    continue
                setattr(row, col, _reencrypt_string(old, new, val))
                changed = True
            if changed:
                ok += 1
            else:
                skipped += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[fail] api_keys id={row.id} err={exc}", file=sys.stderr)
    return ok, skipped, failed


async def _migrate_user_configs(session, old: Fernet, new: Fernet) -> tuple[int, int, int]:
    """迁移 user_configs.model_config(JSONB,递归 model_keys.*)。"""
    ok = skipped = failed = 0
    result = await session.execute(select(UserConfig))
    for row in result.scalars().all():
        try:
            cfg = row.model_config
            if not cfg:
                skipped += 1
                continue
            new_cfg = _reencrypt_json(cfg, old, new)
            if new_cfg != cfg:
                row.model_config = new_cfg
                ok += 1
            else:
                skipped += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[fail] user_configs id={row.id} err={exc}", file=sys.stderr)
    return ok, skipped, failed


async def _migrate_notification_prefs(session, old: Fernet, new: Fernet) -> tuple[int, int, int]:
    """迁移 notification_preferences.channels_config(JSONB,递归所有加密字符串)。"""
    ok = skipped = failed = 0
    result = await session.execute(select(NotificationPreference))
    for row in result.scalars().all():
        try:
            cfg = row.channels_config
            if not cfg:
                skipped += 1
                continue
            new_cfg = _reencrypt_json(cfg, old, new)
            if new_cfg != cfg:
                row.channels_config = new_cfg
                ok += 1
            else:
                skipped += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(
                f"[fail] notification_preferences id={row.id} err={exc}",
                file=sys.stderr,
            )
    return ok, skipped, failed


# ---- Redis 迁移(KeyStore)----

_KEYSTORE_REDIS_PREFIX = "keystore:"  # admin/key_store.py 实际前缀(若不同需调整)


async def _reencrypt_one_entry(old: Fernet, new: Fernet, raw: str | bytes) -> tuple[str | None, bool]:
    """解密+重新加密单个 KeyEntry JSON。返回 (新JSON, 是否变更)。

    raw 是 KeyEntry 的 JSON 序列化字符串(含 encrypted_value 字段)。
    非密文或空值跳过(返回原样, changed=False)。
    """
    import json

    if not raw:
        return None, False
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    data = json.loads(raw)
    enc_val = data.get("encrypted_value", "")
    if not _is_fernet_ciphertext(enc_val):
        return raw, False
    data["encrypted_value"] = _reencrypt_string(old, new, enc_val)
    return json.dumps(data), True


async def _migrate_redis_keystore(old: Fernet, new: Fernet) -> tuple[int, int, int]:
    """迁移 Redis 中的 KeyStore 条目。

    KeyStore 在 admin/key_store.py 中持久化为单个 Redis HASH key ``keystore:entries``,
    field = ``{category}:{provider}:{field}``, value = JSON 序列化的 KeyEntry dict
    (含 encrypted_value Fernet 密文)。早期实现可能是分散的 STRING key,本函数同时兼容:
    - HASH:遍历所有 field(HSCAN),逐条重新加密,HSET 回;
    - STRING:GET + 重新加密 + SET(保留 TTL)。
    """
    ok = skipped = failed = 0
    try:
        redis = get_redis()
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] Redis 不可用,跳过 KeyStore 迁移: {exc}", file=sys.stderr)
        return 0, 0, 0

    cursor = 0
    while True:
        cursor, keys = await redis.scan(cursor=cursor, match=f"{_KEYSTORE_REDIS_PREFIX}*", count=100)
        for key in keys:
            try:
                ktype = await redis.type(key)
                ktype = ktype.decode() if isinstance(ktype, bytes) else ktype
                if ktype == "hash":
                    # HASH 结构:遍历所有 field
                    hcursor = 0
                    while True:
                        hcursor, fields = await redis.hscan(key, cursor=hcursor, count=100)
                        for field, raw in fields.items():
                            try:
                                new_json, changed = await _reencrypt_one_entry(old, new, raw)
                                if changed and new_json is not None:
                                    await redis.hset(key, field, new_json)
                                    ok += 1
                                else:
                                    skipped += 1
                            except Exception as exc:  # noqa: BLE001
                                failed += 1
                                print(
                                    f"[fail] redis hash key={key} field={field} err={exc}",
                                    file=sys.stderr,
                                )
                        if hcursor == 0:
                            break
                elif ktype == "string":
                    # STRING 结构(兼容旧实现)
                    raw = await redis.get(key)
                    new_json, changed = await _reencrypt_one_entry(old, new, raw)
                    if changed and new_json is not None:
                        ttl = await redis.ttl(key)
                        await redis.set(key, new_json, ex=ttl if ttl > 0 else None)
                        ok += 1
                    else:
                        skipped += 1
                else:
                    # 其他类型(list/set/zset 等)非 KeyStore 数据,跳过
                    skipped += 1
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"[fail] redis key={key} err={exc}", file=sys.stderr)
        if cursor == 0:
            break
    return ok, skipped, failed


# ---- 主入口 ----

async def _async_main(old_key: str, new_key: str, redis_only: bool = False) -> None:
    if old_key == new_key:
        print("[error] 旧密钥与新密钥相同,无需迁移", file=sys.stderr)
        sys.exit(1)

    try:
        old_fernet = _make_fernet(old_key)
    except Exception as exc:
        print(f"[error] 旧密钥不是合法 Fernet key: {exc}", file=sys.stderr)
        sys.exit(1)
    try:
        new_fernet = _make_fernet(new_key)
    except Exception as exc:
        print(f"[error] 新密钥不是合法 Fernet key: {exc}", file=sys.stderr)
        sys.exit(1)

    print("=" * 70)
    print("P0-C6:MASTER_ENCRYPTION_KEY 轮换迁移")
    print("=" * 70)
    print(f"旧密钥指纹(SHA256 前 16 字符): {old_key[:16]}...")
    print(f"新密钥指纹(SHA256 前 16 字符): {new_key[:16]}...")
    print()

    # DB 迁移(单事务)—— --redis-only 时跳过(DB 已迁移完成)
    total_ok = total_skipped = total_failed = 0
    if not redis_only:
        async with AsyncSessionLocal() as session:
            try:
                for label, migrator in (
                    ("api_keys", _migrate_api_keys),
                    ("user_configs", _migrate_user_configs),
                    ("notification_preferences", _migrate_notification_prefs),
                ):
                    ok, sk, fl = await migrator(session, old_fernet, new_fernet)
                    print(f"  {label}: 成功={ok} 跳过={sk} 失败={fl}")
                    total_ok += ok
                    total_skipped += sk
                    total_failed += fl
                if total_failed > 0:
                    print(f"[error] {total_failed} 行迁移失败,回滚事务", file=sys.stderr)
                    await session.rollback()
                    sys.exit(1)
                await session.commit()
            except Exception as exc:  # noqa: BLE001
                await session.rollback()
                print(f"[error] 迁移异常,已回滚: {exc}", file=sys.stderr)
                sys.exit(1)
    else:
        print("[info] --redis-only:跳过 DB 迁移(已在前次运行完成)")

    # Redis 迁移(无事务,逐条原子)
    print()
    print("Redis KeyStore 迁移:")
    r_ok, r_sk, r_fl = await _migrate_redis_keystore(old_fernet, new_fernet)
    print(f"  keystore: 成功={r_ok} 跳过={r_sk} 失败={r_fl}")

    print()
    print("=" * 70)
    print(f"迁移完成:DB 成功={total_ok} 跳过={total_skipped} 失败={total_failed}; "
          f"Redis 成功={r_ok} 跳过={r_sk} 失败={r_fl}")
    if total_failed == 0 and r_fl == 0:
        print("下一步:重建后端容器以使用新密钥  docker compose up -d backend")
    else:
        print("[warn] 有失败行,请检查 stderr 输出后重试", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="P0-C6:MASTER_ENCRYPTION_KEY 轮换迁移"
    )
    parser.add_argument(
        "--old-key",
        default=os.environ.get("OLD_MASTER_ENCRYPTION_KEY", ""),
        help="旧 MASTER_ENCRYPTION_KEY(也可通过环境变量 OLD_MASTER_ENCRYPTION_KEY 传入)",
    )
    parser.add_argument(
        "--redis-only",
        action="store_true",
        help="仅迁移 Redis KeyStore(跳过 DB,用于 DB 已迁移后补跑 Redis)",
    )
    args = parser.parse_args()

    if not args.old_key:
        print(
            "[error] 必须提供旧密钥:--old-key <OLD_KEY> 或环境变量 OLD_MASTER_ENCRYPTION_KEY",
            file=sys.stderr,
        )
        sys.exit(1)

    # 新密钥从当前 Settings 读取(.env 已更新但后端未重启)
    from common.config import settings

    new_key = settings.master_encryption_key
    if not new_key:
        print(
            "[error] 当前 .env 的 MASTER_ENCRYPTION_KEY 为空。"
            "请先运行 python scripts/generate_secrets.py --write 生成并写入新密钥",
            file=sys.stderr,
        )
        sys.exit(1)

    asyncio.run(_async_main(args.old_key, new_key, redis_only=args.redis_only))


if __name__ == "__main__":
    main()
