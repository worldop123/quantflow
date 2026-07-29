"""租户注册、登录、Token 刷新、用户查询服务。

- 注册:创建 tenant + admin user + 默认 subscription
- 登录:按 email 查询(RLS 旁路,仅鉴权引导)→ 校验密码 → 签发 token
- 刷新:校验 refresh token → 签发新 access token
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.models import Plan, PlanTemplate, Role, Subscription, Tenant, User
from common.rls import bypass_rls, set_tenant_id
from common.security import (
    TOKEN_TYPE_REFRESH,
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    is_token_revoked,
    revoke_token_jti,
    verify_password,
)
from saas.schemas import TenantCreate, Token

# 各套餐默认配额(老流程回退用:plan_code 未传或 PlanTemplate 表未配置时使用)
_DEFAULT_QUOTAS: dict[Plan, dict[str, int]] = {
    Plan.free: {"max_traders": 1, "max_llm_calls_month": 100, "max_position_usd": 1_000},
    Plan.pro: {"max_traders": 5, "max_llm_calls_month": 10_000, "max_position_usd": 50_000},
    Plan.enterprise: {
        "max_traders": 50,
        "max_llm_calls_month": 100_000,
        "max_position_usd": 1_000_000,
    },
}

# Plan 枚举值 -> 字符串(free/pro/enterprise),用于 plan_code 与 Plan 互转
_PLAN_TO_CODE: dict[Plan, str] = {p: p.value for p in Plan}
_CODE_TO_PLAN: dict[str, Plan] = {p.value: p for p in Plan}


async def _resolve_plan_for_register(
    session: AsyncSession, payload: TenantCreate
) -> tuple[Plan, str, dict[str, int]]:
    """解析注册请求的套餐,返回 (Plan 枚举, plan_code 字符串, 配额 dict)。

    优先级:
    1. payload.plan_code 非空 → 按 code 查 PlanTemplate;查不到抛 ValueError;
       Plan 枚举按 code 是否匹配 free/pro/enterprise 映射,否则用 Plan.free 兜底
       (Subscription.plan 仍为 NOT NULL 的 Plan 枚举,custom code 仅存 plan_code 列)。
    2. payload.plan_code 为空 → 用 payload.plan(Plan 枚举)推导 code 字符串,
       尝试按该 code 查 PlanTemplate 取配额;查不到则回退到内置 _DEFAULT_QUOTAS。

    配额来源 PlanTemplate 时:若 PlanTemplate.is_active=False 抛 ValueError(下架不可新订阅)。
    """
    if payload.plan_code:
        code = payload.plan_code.strip()
        tpl_result = await session.execute(
            select(PlanTemplate).where(PlanTemplate.code == code)
        )
        tpl = tpl_result.scalar_one_or_none()
        if tpl is None:
            raise ValueError(f"套餐模板不存在: {code}")
        if not tpl.is_active:
            raise ValueError(f"套餐已下架,不可订阅: {code}")
        plan_enum = _CODE_TO_PLAN.get(code, Plan.free)
        quotas = {
            "max_traders": tpl.max_traders,
            "max_llm_calls_month": tpl.max_llm_calls_month,
            "max_position_usd": tpl.max_position_usd,
        }
        return plan_enum, code, quotas

    # 老流程:用 Plan 枚举 + 尝试查 PlanTemplate
    plan_enum = payload.plan
    code = _PLAN_TO_CODE[plan_enum]
    tpl_result = await session.execute(
        select(PlanTemplate).where(PlanTemplate.code == code)
    )
    tpl = tpl_result.scalar_one_or_none()
    if tpl is not None and tpl.is_active:
        quotas = {
            "max_traders": tpl.max_traders,
            "max_llm_calls_month": tpl.max_llm_calls_month,
            "max_position_usd": tpl.max_position_usd,
        }
    else:
        # PlanTemplate 未配置或已下架:回退到内置默认配额
        quotas = _DEFAULT_QUOTAS[plan_enum]
    return plan_enum, code, quotas


async def register_tenant(session: AsyncSession, payload: TenantCreate) -> tuple[Tenant, User, Token]:
    """注册新租户:创建 tenant + admin 用户 + 默认订阅,返回新 token。

    套餐解析(2026-07-25 重构):
    - 优先 ``payload.plan_code`` → 查 PlanTemplate 取配额;
    - 否则用 ``payload.plan`` 枚举,尝试按其字符串值查 PlanTemplate,查不到则回退内置默认配额。

    若 slug / email 已存在,或 plan_code 指向的套餐不存在 / 已下架,抛出 ValueError。
    """
    # 检查 slug 唯一(tenants 表无 RLS,可直接查)
    existing_slug = await session.execute(select(Tenant).where(Tenant.slug == payload.slug))
    if existing_slug.scalar_one_or_none() is not None:
        raise ValueError(f"slug 已存在: {payload.slug}")

    # 检查 email 全局唯一(users 表有 RLS,需旁路查询)
    # 注意:bypass_rls 是普通协程(SET LOCAL row_security=off),非异步上下文管理器,
    # 用 await 调用即可;事务结束自动复位。
    await bypass_rls(session)
    existing_email = await session.execute(select(User).where(User.email == payload.admin_email))
    if existing_email.scalar_one_or_none() is not None:
        raise ValueError(f"邮箱已被注册: {payload.admin_email}")

    # 解析套餐(优先 plan_code,否则用 plan 枚举回退)
    plan_enum, plan_code, quotas = await _resolve_plan_for_register(session, payload)

    # 创建租户(plan 字段保存枚举值,便于旧版筛选 / 兼容查询)
    tenant = Tenant(name=payload.name, slug=payload.slug, plan=plan_enum)
    session.add(tenant)
    await session.flush()  # 拿到 tenant.id

    # 设置租户上下文,后续 user/subscription 写入受 RLS 约束(INSERT 需 WITH CHECK,
    # 当前策略仅 USING,但显式设置上下文确保一致)
    await set_tenant_id(session, tenant.id)

    # 创建管理员用户
    admin = User(
        tenant_id=tenant.id,
        email=payload.admin_email,
        hashed_password=hash_password(payload.admin_password),
        role=Role.tenant_admin,
        is_active=True,
    )
    session.add(admin)
    await session.flush()

    # 创建默认订阅(当前周期 30 天)
    now = datetime.now(timezone.utc)
    subscription = Subscription(
        tenant_id=tenant.id,
        plan=plan_enum,
        plan_code=plan_code,
        max_traders=quotas["max_traders"],
        max_llm_calls_month=quotas["max_llm_calls_month"],
        max_position_usd=quotas["max_position_usd"],
        period_start=now,
        period_end=now + timedelta(days=30),
        is_active=True,
    )
    session.add(subscription)

    # ---- QF-P1-7:注册即默认系统级配置(用户要求"注册即默认系统及配置可自定义详细设置")----
    # 显式创建 3 行默认配置,避免用户首次访问 settings/risk/notifications 时才 get_or_create
    await _create_default_user_configs(session, tenant.id, admin.id)

    token = Token(
        access_token=create_access_token(admin.id, tenant.id, admin.role.value),
        refresh_token=create_refresh_token(admin.id, tenant.id),
    )
    return tenant, admin, token


async def _create_default_user_configs(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
) -> None:
    """为新租户/用户创建默认系统级配置(QF-P1-7)。

    创建 4 类默认配置:
    1. UserConfig — 默认模型选择(DeepSeek V4-Flash 决策 / V4-Pro 分析/进化),
       其余字段(trading_preferences / strategy_overrides / notification_preferences / language)
       走 ORM default lambda 自动填充;
    2. NotificationPreference — in_app 默认开启,其余 14 渠道默认关闭;
    3. RiskConfig — 应用 balanced 预设(系统默认推荐,风险与收益平衡),trader_id=None 表示租户级默认;
    4. StrategySubscription — 预订阅全部系统示范策略(is_system_default=True),
       trader_id=None(暂不创建跟单交易员,用户配置交易所后可激活),系统策略免分润(fee=0)。

    幂等:调用方需保证在新建用户上下文中调用(已存在配置的租户/用户不应再调用本函数)。
    延迟 import 避免模块加载循环依赖:saas.auth_service → notifications/risk/strategy_market → saas.kms。

    用户注册即获得默认系统及配置,后续可在 settings/risk/notifications/strategy-market
    页面自定义详细设置(对齐用户诉求"用户注册即默认系统及配置可自定义详细设置")。
    """
    from common.config import settings as _app_settings
    from common.models import (
        NotificationPreference,
        RiskConfig,
        UserConfig,
    )
    from notifications.preferences import DEFAULT_CHANNELS_CONFIG
    from risk.profiles import PROFILE_BALANCED, RISK_PROFILES
    from strategy_market.models import (
        ListingStatus,
        StrategyListing,
        StrategySubscription,
        SubscriptionStatus,
    )

    # 1. 用户自定义配置:默认模型选择 DeepSeek V4-Flash(决策)/ V4-Pro(分析/进化)
    flash_model = _app_settings.deepseek_flash_model or "deepseek-v4-flash"
    pro_model = _app_settings.deepseek_pro_model or "deepseek-v4-pro"
    user_config = UserConfig(
        user_id=user_id,
        model_config={
            "model_keys": {},  # 用户未填 Key,空 dict(调用时回退系统级 KeyStore)
            "default_models": {
                "core_decision": flash_model,
                "core_analysis": pro_model,
                "core_evolution": pro_model,
            },
        },
    )
    session.add(user_config)

    # 2. 通知偏好:in_app 默认开启,其余 14 渠道默认关闭(深拷贝避免共享引用)
    notif_pref = NotificationPreference(
        tenant_id=tenant_id,
        user_id=user_id,
        channels_config={ch: dict(cfg) for ch, cfg in DEFAULT_CHANNELS_CONFIG.items()},
    )
    session.add(notif_pref)

    # 3. 租户级风控配置:应用 balanced 预设(系统默认推荐,风险与收益平衡)
    #    trader_id=None 表示租户级默认,后续交易员级可覆盖
    risk_config = RiskConfig(
        tenant_id=tenant_id,
        trader_id=None,
        config=dict(RISK_PROFILES[PROFILE_BALANCED]),
        is_active=True,
    )
    session.add(risk_config)

    # 4. 预订阅全部系统示范策略(is_system_default=True,由 seed.py 预置的 3 个策略)
    #    trader_id=None:注册时无交易所/API Key,暂不创建跟单交易员;
    #    用户后续配置交易所后,可在策略市场页面激活创建跟单交易员(更新 trader_id)。
    #    系统策略 monthly_fee=0,免分润(fee_paid/owner_revenue/platform_revenue 默认 0)。
    #    StrategyListing 为全局共享表(不纳入 RLS),当前租户上下文可安全查询;
    #    StrategySubscription 纳入 RLS,当前已 set_tenant_id,INSERT 通过 WITH CHECK。
    system_listings_result = await session.execute(
        select(StrategyListing).where(
            StrategyListing.is_system_default.is_(True),
            StrategyListing.status == ListingStatus.active,
        )
    )
    for listing in system_listings_result.scalars().all():
        session.add(
            StrategySubscription(
                tenant_id=tenant_id,
                user_id=user_id,
                listing_id=listing.id,
                trader_id=None,  # 预订阅:暂不创建跟单交易员
                status=SubscriptionStatus.active,
            )
        )


async def authenticate(session: AsyncSession, email: str, password: str) -> User | None:
    """按 email 查询并校验密码。登录场景无租户上下文,临时旁路 RLS。

    返回 User 或 None(凭据无效)。注意:本函数仅用于鉴权引导,
    调用方应在拿到 user 后,通过 set_tenant_id 进入正常租户上下文。
    """
    # H15:已移除调试日志(原 debug.auth 泄露 email / 密码校验结果 / 用户状态)
    await bypass_rls(session)
    result = await session.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        return None
    # 2026-07-26 PERF:bcrypt 是 CPU 密集(~250ms),在饱和的事件循环中同步调用
    # 会阻塞所有 await(市场数据轮询 + 登录 + WS 推送),实测登录 30-120s 超时。
    # 用 asyncio.to_thread 移到线程池,释放事件循环处理其他协程。
    if not await asyncio.to_thread(verify_password, password, user.hashed_password):
        return None
    return user


async def login(session: AsyncSession, email: str, password: str) -> Token | None:
    """登录:校验凭据并签发 access + refresh token。"""
    user = await authenticate(session, email, password)
    if user is None:
        return None
    return Token(
        access_token=create_access_token(user.id, user.tenant_id, user.role.value),
        refresh_token=create_refresh_token(user.id, user.tenant_id),
    )


async def refresh_access_token(session: AsyncSession, refresh_token: str) -> Token:
    """校验 refresh token,签发新的 access + refresh token。

    失败抛 TokenError。H7:校验 refresh token 是否已被撤销(改密 / 登出)。
    M2(2026-07-26):refresh token 轮换 —— 旧 refresh token 使用后立即撤销(jti 入黑名单),
    防止同一 refresh token 被多次复用(并行多 token 长期有效扩大窃取窗口)。
    """
    payload = decode_token(refresh_token)
    if payload.get("type") != TOKEN_TYPE_REFRESH:
        raise TokenError("非 refresh token")

    user_id_raw = payload.get("sub")
    tenant_id_raw = payload.get("tid")
    if not user_id_raw or not tenant_id_raw:
        raise TokenError("token 缺少必要字段")

    user_id = uuid.UUID(str(user_id_raw))
    tenant_id = uuid.UUID(str(tenant_id_raw))

    # H7:检查 refresh token 是否已被撤销(登出 / 改密)。
    # Redis 不可用时降级放行(不阻断刷新流程)。
    if await is_token_revoked(payload):
        raise TokenError("token 已被撤销")

    # 进入租户上下文后查询用户(RLS 生效)
    await set_tenant_id(session, tenant_id)
    user = await get_user_by_id(session, user_id)
    if user is None or not user.is_active:
        raise TokenError("用户不存在或已禁用")

    # M2:refresh token 轮换 —— 撤销旧 refresh token,防止重复使用。
    # 旧 token 的 jti 加入 Redis 黑名单,TTL = 剩余有效期;此后该 token 再来刷新
    # 会被上面的 is_token_revoked 拦截。Redis 不可用时降级(不阻断本次刷新)。
    old_jti = payload.get("jti")
    old_exp = payload.get("exp")
    if old_jti and old_exp:
        try:
            await revoke_token_jti(str(old_jti), int(old_exp))
        except Exception as exc:  # noqa: BLE001
            logger.warning("M2 撤销旧 refresh token jti 失败(降级放行): %s", exc)

    return Token(
        access_token=create_access_token(user.id, user.tenant_id, user.role.value),
        refresh_token=create_refresh_token(user.id, user.tenant_id),
    )


async def get_user_by_id(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """按 id 查询用户。调用方需先设置租户上下文(set_tenant_id)或旁路 RLS。"""
    result = await session.execute(select(User).where(User.id == user_id))
    return result.scalar_one_or_none()
