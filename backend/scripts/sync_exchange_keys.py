"""同步 .env 交易所 API Key 到数据库 api_keys 表。

读取 .env 中配置的交易所凭证(OKX_DEMO / OKX_LIVE / BINANCE_TESTNET / BINANCE_LIVE /
BYBIT_TESTNET / BYBIT_LIVE),与数据库 ``api_keys`` 表对比,不一致则更新(加密存储)。

用途:用户在 ``sddsds_整理_明文版.md`` 提供的交易所 Key 写入 .env 后,此脚本把
Key 同步到数据库,确保实际下单(``connection_manager`` 从 ``api_keys`` 表读)与
管理端展示(``KeyStore`` 从 .env 读)一致。

安全设计:
- 先解密数据库现有凭证与 .env 对比,完全一致则跳过(不无谓写入,避免覆盖正确值);
- 不一致才更新(加密后落库),并输出前 4 位对比便于人工核验;
- 缺失则新建(按主租户 + exchange + is_testnet 唯一)。

用法(容器内)::

    docker exec cc-backend uv run python scripts/sync_exchange_keys.py
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from dotenv import dotenv_values
from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Exchange
from saas.kms import decrypt_api_key, encrypt_api_key

# 主租户 ID(动态从数据库获取,不再硬编码,避免 DB 重建后 tenant_id 变化)。
MAIN_TENANT: uuid.UUID | None = None
MAIN_USER: uuid.UUID | None = None

# (env_prefix, exchange, is_testnet, has_passphrase)
# env_prefix 对应 .env 变量名前缀(如 OKX_DEMO_API_KEY / OKX_DEMO_API_SECRET / OKX_DEMO_PASSPHRASE)。
CREDENTIALS: list[tuple[str, Exchange, bool, bool]] = [
    ("OKX_DEMO", Exchange.okx, True, True),
    ("OKX_LIVE", Exchange.okx, False, True),
    ("BINANCE_TESTNET", Exchange.binance, True, False),
    ("BINANCE_LIVE", Exchange.binance, False, False),
    ("BYBIT_TESTNET", Exchange.bybit, True, False),
    ("BYBIT_LIVE", Exchange.bybit, False, False),
]


def _mask(value: str) -> str:
    """脱敏:保留前 4 + 后 4 位,中间星号(便于人工核验而非泄露)。"""
    if not value or len(value) <= 10:
        return "***"
    return f"{value[:4]}...{value[-4:]}"


async def sync() -> None:
    global MAIN_TENANT, MAIN_USER
    dotenv = dotenv_values(".env")
    updated = 0
    skipped = 0
    created = 0
    errors = 0

    async with AsyncSessionLocal() as session:
        # 动态获取租户和用户
        from sqlalchemy import text as sa_text
        r = await session.execute(sa_text("SELECT id FROM tenants LIMIT 1"))
        tenant_row = r.first()
        if not tenant_row:
            print("[ERROR] 无租户,请先创建租户")
            return
        MAIN_TENANT = tenant_row[0]

        r = await session.execute(sa_text("SELECT id FROM users LIMIT 1"))
        user_row = r.first()
        MAIN_USER = user_row[0] if user_row else None
        print(f"[INFO] tenant_id={MAIN_TENANT} user_id={MAIN_USER}")
        for prefix, exchange, is_testnet, has_pass in CREDENTIALS:
            label = f"{prefix}({exchange.value},testnet={is_testnet})"
            try:
                key = (dotenv.get(f"{prefix}_API_KEY") or "").strip()
                secret = (dotenv.get(f"{prefix}_API_SECRET") or "").strip()
                passphrase = ""
                if has_pass:
                    passphrase = (dotenv.get(f"{prefix}_PASSPHRASE") or "").strip()

                if not key or not secret:
                    print(f"[SKIP] {label}: .env 未配置 key/secret,跳过")
                    skipped += 1
                    continue

                # 查现有记录(取最新一条;正常每租户每 exchange+testnet 仅一条)
                result = await session.execute(
                    select(ApiKey)
                    .where(
                        ApiKey.tenant_id == MAIN_TENANT,
                        ApiKey.exchange == exchange,
                        ApiKey.is_testnet == is_testnet,
                    )
                    .order_by(ApiKey.created_at.desc())
                    .limit(1)
                )
                existing: ApiKey | None = result.scalar_one_or_none()

                if existing is not None:
                    # 解密数据库现有凭证对比
                    cur_key, cur_secret, cur_pass = decrypt_api_key(
                        existing.encrypted_key,
                        existing.encrypted_secret,
                        existing.encrypted_passphrase,
                    )
                    same = (
                        cur_key == key
                        and cur_secret == secret
                        and (not has_pass or cur_pass == passphrase)
                    )
                    if same:
                        print(f"[OK]    {label}: 数据库凭证与 .env 一致,无需更新")
                        skipped += 1
                        continue
                    # 不一致,更新(加密后落库)
                    enc_key, enc_secret, enc_pass = encrypt_api_key(
                        key, secret, passphrase or None
                    )
                    existing.encrypted_key = enc_key
                    existing.encrypted_secret = enc_secret
                    existing.encrypted_passphrase = enc_pass
                    await session.flush()
                    print(
                        f"[UPDATE]{label}: 已更新 "
                        f"DB[{_mask(cur_key)}→{_mask(key)}] "
                        f"secret[{_mask(cur_secret)}→{_mask(secret)}]"
                    )
                    updated += 1
                else:
                    # 不存在,新建
                    enc_key, enc_secret, enc_pass = encrypt_api_key(
                        key, secret, passphrase or None
                    )
                    new_ak = ApiKey(
                        tenant_id=MAIN_TENANT,
                        user_id=MAIN_USER,
                        exchange=exchange,
                        label=f"{prefix}({exchange.value},testnet={is_testnet})",
                        is_testnet=is_testnet,
                        encrypted_key=enc_key,
                        encrypted_secret=enc_secret,
                        encrypted_passphrase=enc_pass,
                        permissions={"spot": True, "futures": True, "options": False, "withdraw": False},
                    )
                    session.add(new_ak)
                    await session.flush()
                    print(f"[CREATE]{label}: 新增凭证记录 key={_mask(key)}")
                    created += 1
            except Exception as exc:  # noqa: BLE001 - 单条失败不阻断其他
                errors += 1
                print(f"[ERROR] {label}: {exc}")

        await session.commit()

    print(
        f"\n同步完成: 新增={created} 更新={updated} 跳过={skipped} 错误={errors}"
    )


if __name__ == "__main__":
    asyncio.run(sync())
