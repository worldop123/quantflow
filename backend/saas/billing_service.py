"""订阅配额检查与用量统计。

- 交易员席位:实时查 users 表
- LLM 调用:Redis 月度计数器(key: llm:{tenant_id}:{YYYYMM})
- 持仓敞口:Redis 实时敞口计数器(key: exposure:{tenant_id}),由持仓模块维护
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.models import Role, Subscription, User
from common.redis_client import get_redis
from saas.schemas import UsageStats


def _period() -> str:
    """当前计费月份(YYYYMM,UTC)。"""
    return datetime.now(timezone.utc).strftime("%Y%m")


def _llm_key(tenant_id: uuid.UUID, period: str | None = None) -> str:
    return f"llm:{tenant_id}:{period or _period()}"


def _exposure_key(tenant_id: uuid.UUID) -> str:
    return f"exposure:{tenant_id}"


async def _active_subscription(session: AsyncSession, tenant_id: uuid.UUID) -> Subscription:
    """取租户当前有效订阅,不存在抛 ValueError。"""
    result = await session.execute(
        select(Subscription).where(
            Subscription.tenant_id == tenant_id,
            Subscription.is_active.is_(True),
        )
    )
    sub = result.scalar_one_or_none()
    if sub is None:
        raise ValueError("租户无有效订阅")
    return sub


async def _count_active_traders(session: AsyncSession, tenant_id: uuid.UUID) -> int:
    result = await session.execute(
        select(func.count(User.id)).where(
            User.tenant_id == tenant_id,
            User.role == Role.trader,
            User.is_active.is_(True),
        )
    )
    return int(result.scalar_one())


async def check_trader_quota(session: AsyncSession, tenant_id: uuid.UUID) -> bool:
    """检查当前活跃交易员数 < max_traders。"""
    sub = await _active_subscription(session, tenant_id)
    active = await _count_active_traders(session, tenant_id)
    return active < sub.max_traders


async def check_llm_quota(session: AsyncSession, tenant_id: uuid.UUID) -> bool:
    """检查本月 LLM 调用数 < max_llm_calls_month。"""
    sub = await _active_subscription(session, tenant_id)
    redis = get_redis()
    used = await _llm_usage(redis, tenant_id)
    return used < sub.max_llm_calls_month


async def check_position_quota(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    notional_usd: int,
) -> bool:
    """检查(当前持仓敞口 + 新增 notional_usd) <= max_position_usd。

    当前敞口从 Redis 计数器读取(由持仓模块实时维护),默认 0。
    """
    sub = await _active_subscription(session, tenant_id)
    redis = get_redis()
    current = await _current_exposure(redis, tenant_id)
    return current + notional_usd <= sub.max_position_usd


async def _llm_usage(redis: Redis, tenant_id: uuid.UUID) -> int:
    raw = await redis.get(_llm_key(tenant_id))
    return int(raw) if raw else 0


async def _current_exposure(redis: Redis, tenant_id: uuid.UUID) -> int:
    raw = await redis.get(_exposure_key(tenant_id))
    return int(raw) if raw else 0


async def increment_llm_usage(tenant_id: uuid.UUID) -> int:
    """Redis INCR 月度 LLM 计数,返回自增后的值。

    key 形如 `llm:{tenant_id}:{YYYYMM}`,并设置 32 天过期(覆盖月度窗口)。
    """
    redis = get_redis()
    key = _llm_key(tenant_id)
    new_val = await redis.incr(key)
    # 首次创建时设置 TTL,避免脏数据长期残留
    if new_val == 1:
        await redis.expire(key, 60 * 60 * 24 * 32)
    return new_val


async def get_usage_stats(session: AsyncSession, tenant_id: uuid.UUID) -> UsageStats:
    """返回当前计费周期的用量与配额快照。"""
    sub = await _active_subscription(session, tenant_id)
    redis = get_redis()
    period = _period()
    llm_calls = await _llm_usage(redis, tenant_id)
    active_traders = await _count_active_traders(session, tenant_id)
    position_usd = await _current_exposure(redis, tenant_id)
    return UsageStats(
        tenant_id=tenant_id,
        period=period,
        llm_calls=llm_calls,
        max_llm_calls_month=sub.max_llm_calls_month,
        active_traders=active_traders,
        max_traders=sub.max_traders,
        position_usd=position_usd,
        max_position_usd=sub.max_position_usd,
    )
