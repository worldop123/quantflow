"""系统启动时引导默认管理员账号。

首次启动检测无 super_admin 时自动创建 admin@admin.com,
并将遗留 admin_emails 白名单用户迁移为 super_admin Role。

P0-C7:default_admin_password 不再硬编码默认值。生产环境必须通过 .env
显式配置强密码(>=12 字符,非弱口令),否则启动失败(fail-fast);
开发环境留空时回退到弱口令 adminAdmin123 仅保证 dev 可用性。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from common.config import settings
from common.db import AsyncSessionLocal
from common.models import Plan, Role, Subscription, Tenant, User
from common.rls import bypass_rls
from common.security import hash_password

logger = logging.getLogger(__name__)

_DEFAULT_TENANT_SLUG = "system"
_DEFAULT_TENANT_NAME = "System Tenant"
_QUOTAS = {"max_traders": 50, "max_llm_calls_month": 100_000, "max_position_usd": 1_000_000}

# P0-C7:已知弱密码黑名单,无论 .env 配置什么都拒绝使用(防止用户图省事设弱口令)。
_WEAK_PASSWORD_BLACKLIST: frozenset[str] = frozenset({
    "adminAdmin123",
    "admin123",
    "password",
    "12345678",
    "admin",
    "change-me",
    "",
})


def _resolve_admin_password() -> str:
    """解析首次启动使用的管理员密码。

    P0-C7 安全策略:
    - 生产(APP_ENV=production):``default_admin_password`` 必须非空、不在弱密码黑名单、
      且长度 >= 12,否则 raise RuntimeError 阻止启动;
    - 开发:留空或弱口令仅 logger.warning,沿用配置值(保持 dev 环境可用性,
      避免每次重启生成临时密码导致 test_all_pages.py 等自动化测试登录失败)。

    M1(2026-07-26):生产环境额外强制密码复杂度(4 类字符至少命中 3 类),
    与 saas/schemas._validate_password_complexity 保持一致。

    Returns:
        明文密码(将经 hash_password 加密后落库)。
    """
    pwd = settings.default_admin_password or ""
    if settings.app_env == "production":
        if pwd in _WEAK_PASSWORD_BLACKLIST:
            raise RuntimeError(
                "[P0-C7] production 环境的 DEFAULT_ADMIN_PASSWORD 未配置或为弱密码。"
                "请在 .env 中设置强密码(>=12 字符,含大小写字母+数字+符号),"
                "且不得使用 adminAdmin123 / admin123 / password 等已知弱口令。"
            )
        if len(pwd) < 12:
            raise RuntimeError(
                "[P0-C7] production 环境的 DEFAULT_ADMIN_PASSWORD 长度不足 12 字符。"
                "请设置更强的密码(>=12 字符,含大小写字母+数字+符号)。"
            )
        # M1:生产环境强制复杂度校验(4 类字符至少 3 类)
        try:
            from saas.schemas import _validate_password_complexity

            _validate_password_complexity(pwd)
        except ValueError as exc:
            raise RuntimeError(
                f"[M1] production 环境的 DEFAULT_ADMIN_PASSWORD 复杂度不足: {exc}"
                "需同时包含小写字母 / 大写字母 / 数字 / 特殊字符中的至少 3 类。"
            ) from exc
        return pwd
    # 开发环境:留空时回退到 dev 默认 adminAdmin123(保持 test_all_pages.py 等兼容)
    if not pwd:
        logger.warning(
            "[P0-C7] DEFAULT_ADMIN_PASSWORD 未配置,开发环境回退到默认弱口令 'adminAdmin123'。"
            "生产环境必须通过 .env 配置强密码。"
        )
        return "adminAdmin123"
    if pwd in _WEAK_PASSWORD_BLACKLIST or len(pwd) < 8:
        logger.warning(
            "[P0-C7] DEFAULT_ADMIN_PASSWORD 为弱口令(长度=%d),开发环境允许但生产环境必须替换。",
            len(pwd),
        )
    return pwd


async def ensure_default_admin() -> None:
    """首次启动时创建默认 super_admin 账号 + 迁移遗留白名单用户。

    幂等:已存在 super_admin 则仅做白名单迁移。失败仅日志不阻断启动。

    P0-C7:生产环境若未配置 DEFAULT_ADMIN_PASSWORD,直接 raise 阻止启动
    (返回的异常会冒泡到 lifespan,uvicorn 会以非零退出码退出)。
    """
    try:
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            # 1. 检查是否已有 super_admin
            result = await session.execute(
                select(User).where(User.role == Role.super_admin).limit(1)
            )
            has_super_admin = result.scalar_one_or_none() is not None

            # 2. 迁移遗留 admin_emails 用户为 super_admin
            migrated = 0
            if settings.admin_emails:
                legacy = await session.execute(
                    select(User).where(User.email.in_(settings.admin_emails))
                )
                for user in legacy.scalars():
                    if user.role != Role.super_admin:
                        user.role = Role.super_admin
                        migrated += 1

            # 3. 首次启动创建默认管理员
            if not has_super_admin:
                # P0-C7:解析密码(生产未配置则 raise 阻止启动)
                admin_password = _resolve_admin_password()

                # 确保 system 租户存在
                tenant_result = await session.execute(
                    select(Tenant).where(Tenant.slug == _DEFAULT_TENANT_SLUG)
                )
                tenant = tenant_result.scalar_one_or_none()
                if tenant is None:
                    tenant = Tenant(
                        name=_DEFAULT_TENANT_NAME,
                        slug=_DEFAULT_TENANT_SLUG,
                        plan=Plan.enterprise,
                    )
                    session.add(tenant)
                    await session.flush()

                # 创建默认订阅
                sub_result = await session.execute(
                    select(Subscription).where(Subscription.tenant_id == tenant.id)
                )
                if sub_result.scalar_one_or_none() is None:
                    now = datetime.now(timezone.utc)
                    session.add(Subscription(
                        tenant_id=tenant.id,
                        plan=Plan.enterprise,
                        max_traders=_QUOTAS["max_traders"],
                        max_llm_calls_month=_QUOTAS["max_llm_calls_month"],
                        max_position_usd=_QUOTAS["max_position_usd"],
                        period_start=now,
                        period_end=now + timedelta(days=3650),
                        is_active=True,
                    ))

                # 创建默认管理员用户
                admin_email = settings.default_admin_email
                admin_result = await session.execute(
                    select(User).where(User.email == admin_email)
                )
                admin_user = admin_result.scalar_one_or_none()
                if admin_user is None:
                    admin_user = User(
                        tenant_id=tenant.id,
                        email=admin_email,
                        hashed_password=hash_password(admin_password),
                        role=Role.super_admin,
                        is_active=True,
                        language="zh",
                    )
                    session.add(admin_user)
                    logger.info(
                        "默认管理员已创建: %s (Role.super_admin)", admin_email
                    )
                else:
                    admin_user.role = Role.super_admin
                    admin_user.hashed_password = hash_password(admin_password)
                    logger.info("默认管理员已存在,已更新为 super_admin: %s", admin_email)

            await session.commit()
            if migrated > 0:
                logger.info("遗留 admin_emails 白名单迁移: %d 个用户升为 super_admin", migrated)
    except RuntimeError:
        # P0-C7:生产环境未配置密码,向上抛出阻止启动
        raise
    except Exception as exc:
        logger.exception("引导默认管理员失败(不阻断启动): %s", exc)
