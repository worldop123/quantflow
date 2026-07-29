"""策略市场路由:浏览 / 详情 / 绩效曲线 / 对比 / 订阅 / 上架 / 我的上架。

路由前缀由 ``main.py`` 挂载到 ``/api/v1/market``:
- GET    /strategies                       浏览市场(分页 / 筛选 / 排序)
- GET    /strategies/{listing_id}          上架策略详情
- GET    /strategies/{listing_id}/performance  绩效曲线
- POST   /strategies/compare               多策略对比
- POST   /subscribe/{listing_id}           订阅(分润 + 复制策略到新跟单交易员)
- DELETE /subscribe/{listing_id}           取消订阅
- POST   /strategies/generate              推理模型生成策略(DeepSeek-Pro,需租户管理员)
- POST   /list                             上架自己的策略(需绩效达标)
- GET    /my-listings                      我的上架

权限:
- 浏览 / 详情 / 绩效 / 对比:任意已认证角色可读(市场公开);
- 订阅 / 取消订阅 / 上架 / 我的上架:trader / tenant_admin。
策略配置参数(``params``)仅对作者本人(``my-listings``)可见,未订阅前不公开,
避免作者私有策略细节泄露;历史绩效(``perf_metrics`` / 绩效曲线)全透明展示。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_db
from common.errors import sanitize_error_detail
from common.models import Role, User
from common.rls import set_tenant_id
from saas.dependencies import require_role
from strategy_market.models import (
    StrategyListing,
    StrategyPerformance,
    StrategySubscription,
)
from strategy_market.service import (
    DEFAULT_PAGE_SIZE,
    get_strategy_market_service,
)

strategy_market_router = APIRouter(prefix="/api/v1/market", tags=["strategy-market"])


# ---------------- schemas ----------------


class ListingSummary(BaseModel):
    """上架策略摘要(不含私有策略参数,市场公开浏览用)。"""

    id: uuid.UUID
    name: str
    description: str
    strategy_type: str
    perf_metrics: dict[str, Any] = Field(default_factory=dict)
    subscription_count: int
    price: Decimal
    monthly_fee: Decimal
    status: str
    created_at: datetime
    # 是否为系统示范策略(SD-1):True=系统预置免费策略,False=用户上架
    is_system_default: bool = False

    model_config = {"from_attributes": True}


class ListingFull(ListingSummary):
    """上架策略完整信息(含可复制参数,仅作者本人可见)。"""

    owner_tenant_id: uuid.UUID
    owner_user_id: uuid.UUID
    source_trader_id: uuid.UUID | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime


class BrowseResponse(BaseModel):
    """浏览市场响应。"""

    items: list[ListingSummary]
    total: int
    page: int
    page_size: int


class PerformancePoint(BaseModel):
    """绩效曲线单点。"""

    timestamp: datetime
    returns: float
    sharpe: float
    max_drawdown: float
    win_rate: float

    model_config = {"from_attributes": True}


class CompareItem(BaseModel):
    """对比条目:策略摘要 + 最新绩效 + 曲线。"""

    listing: ListingSummary
    perf_metrics: dict[str, Any] = Field(default_factory=dict)
    curve: list[PerformancePoint] = Field(default_factory=list)


class ListStrategyRequest(BaseModel):
    """上架请求体。"""

    source_trader_id: uuid.UUID
    name: str
    description: str = ""
    price: Decimal = Decimal("0")
    monthly_fee: Decimal = Decimal("0")


class GenerateStrategyRequest(BaseModel):
    """推理模型生成策略请求体。"""

    prompt: str = Field(..., min_length=1, description="自然语言策略需求描述")


class GenerateStrategyResponse(BaseModel):
    """推理模型生成策略响应体。"""

    success: bool
    plugin_name: str | None = None
    backtest: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class SubscribeResponse(BaseModel):
    """订阅响应。"""

    subscription_id: uuid.UUID
    listing_id: uuid.UUID
    trader_id: uuid.UUID | None
    fee_paid: Decimal
    owner_revenue: Decimal
    platform_revenue: Decimal
    subscribed_at: datetime


class UnsubscribeResponse(BaseModel):
    """取消订阅响应。"""

    subscription_id: uuid.UUID
    listing_id: uuid.UUID
    status: str
    cancelled_at: datetime | None


# ---------------- 辅助 ----------------


def _to_summary(listing: StrategyListing) -> ListingSummary:
    """ORM -> 摘要(隐藏 params)。"""
    status_val = listing.status.value if hasattr(listing.status, "value") else str(listing.status)
    return ListingSummary(
        id=listing.id,
        name=listing.name,
        description=listing.description,
        strategy_type=listing.strategy_type,
        perf_metrics=dict(listing.perf_metrics or {}),
        subscription_count=listing.subscription_count or 0,
        price=listing.price,
        monthly_fee=listing.monthly_fee,
        status=status_val,
        created_at=listing.created_at,
        is_system_default=bool(getattr(listing, "is_system_default", False)),
    )


def _to_full(listing: StrategyListing) -> ListingFull:
    """ORM -> 完整(含 params)。"""
    status_val = listing.status.value if hasattr(listing.status, "value") else str(listing.status)
    return ListingFull(
        id=listing.id,
        name=listing.name,
        description=listing.description,
        strategy_type=listing.strategy_type,
        perf_metrics=dict(listing.perf_metrics or {}),
        subscription_count=listing.subscription_count or 0,
        price=listing.price,
        monthly_fee=listing.monthly_fee,
        status=status_val,
        created_at=listing.created_at,
        owner_tenant_id=listing.owner_tenant_id,
        owner_user_id=listing.owner_user_id,
        source_trader_id=listing.source_trader_id,
        params=dict(listing.params or {}),
        updated_at=listing.updated_at,
    )


# ---------------- 浏览 / 详情 / 绩效 / 对比 ----------------


@strategy_market_router.get("/strategies", response_model=BrowseResponse)
async def browse_strategies(
    strategy_type: str | None = Query(None, description="按策略类型筛选"),
    # M10(2026-07-26):排序字段限定白名单,非法值直接返回 422(原 str 接受任意值,
    # 虽 service 层用 == 比较不会 getattr 报错,但白名单可在路由层早筛并清晰反馈)。
    sort: Literal["sharpe", "returns", "subscription_count", "created_at"] = Query(
        "sharpe", description="排序字段:sharpe/returns/subscription_count/created_at"
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=100),
    is_system_default: bool | None = Query(
        None, description="筛选系统示范策略:True=仅系统策略/False=仅用户上架/不传=全部"
    ),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> BrowseResponse:
    """浏览策略市场(仅 active),支持类型筛选 / 系统策略筛选 / 多字段排序。"""
    await set_tenant_id(session, user.tenant_id)
    service = get_strategy_market_service()
    result = await service.browse(
        strategy_type=strategy_type,
        sort=sort,
        page=page,
        page_size=page_size,
        is_system_default=is_system_default,
    )
    return BrowseResponse(
        items=[_to_summary(l) for l in result["items"]],
        total=result["total"],
        page=result["page"],
        page_size=result["page_size"],
    )


@strategy_market_router.get("/strategies/{listing_id}", response_model=ListingSummary)
async def get_strategy_detail(
    listing_id: uuid.UUID,
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> ListingSummary:
    """获取上架策略详情(不含私有策略参数)。"""
    await set_tenant_id(session, user.tenant_id)
    service = get_strategy_market_service()
    listing = await service.get_listing(listing_id)
    if listing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="策略不存在")
    return _to_summary(listing)


@strategy_market_router.get(
    "/strategies/{listing_id}/performance", response_model=list[PerformancePoint]
)
async def get_performance_curve(
    listing_id: uuid.UUID,
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> list[PerformancePoint]:
    """获取策略绩效曲线(按时间正序的快照列表)。"""
    await set_tenant_id(session, user.tenant_id)
    service = get_strategy_market_service()
    curve: list[StrategyPerformance] = await service.get_performance_curve(listing_id)
    return [PerformancePoint.model_validate(p) for p in curve]


@strategy_market_router.post("/strategies/compare", response_model=list[CompareItem])
async def compare_strategies(
    listing_ids: list[uuid.UUID],
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> list[CompareItem]:
    """对比多个策略的绩效(并排展示详情 + 最新绩效 + 曲线)。"""
    await set_tenant_id(session, user.tenant_id)
    if not listing_ids:
        return []
    if len(listing_ids) > 10:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="对比数量上限 10 个"
        )
    service = get_strategy_market_service()
    items = await service.compare(listing_ids)
    return [
        CompareItem(
            listing=_to_summary(it["listing"]),
            perf_metrics=dict(it["perf_metrics"] or {}),
            curve=[PerformancePoint.model_validate(p) for p in it["curve"]],
        )
        for it in items
    ]


# ---------------- 订阅 / 取消订阅 ----------------


@strategy_market_router.post(
    "/subscribe/{listing_id}", response_model=SubscribeResponse, status_code=201
)
async def subscribe_strategy(
    listing_id: uuid.UUID,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> SubscribeResponse:
    """订阅策略:结算订阅费(分润)+ 复制策略参数到新跟单交易员。"""
    await set_tenant_id(session, user.tenant_id)
    service = get_strategy_market_service()
    try:
        sub: StrategySubscription = await service.subscribe(
            tenant_id=user.tenant_id, user_id=user.id, listing_id=listing_id
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=sanitize_error_detail(exc, context="strategy_market.subscribe"),
        )
    return SubscribeResponse(
        subscription_id=sub.id,
        listing_id=sub.listing_id,
        trader_id=sub.trader_id,
        fee_paid=sub.fee_paid,
        owner_revenue=sub.owner_revenue,
        platform_revenue=sub.platform_revenue,
        subscribed_at=sub.subscribed_at,
    )


@strategy_market_router.delete(
    "/subscribe/{listing_id}", response_model=UnsubscribeResponse
)
async def unsubscribe_strategy(
    listing_id: uuid.UUID,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> UnsubscribeResponse:
    """取消订阅:标记取消、订阅数 -1、停止跟单交易员。"""
    await set_tenant_id(session, user.tenant_id)
    service = get_strategy_market_service()
    sub = await service.unsubscribe(tenant_id=user.tenant_id, listing_id=listing_id)
    if sub is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="未找到有效订阅"
        )
    status_val = sub.status.value if hasattr(sub.status, "value") else str(sub.status)
    return UnsubscribeResponse(
        subscription_id=sub.id,
        listing_id=sub.listing_id,
        status=status_val,
        cancelled_at=sub.cancelled_at,
    )


# ---------------- 上架 / 我的上架 ----------------


@strategy_market_router.post(
    "/strategies/generate",
    response_model=GenerateStrategyResponse,
    status_code=200,
)
async def generate_strategy(
    payload: GenerateStrategyRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.super_admin)),
    session: AsyncSession = Depends(get_db),
) -> GenerateStrategyResponse:
    """用 DeepSeek-Pro 根据自然语言生成交易策略并注册为插件(需租户管理员权限)。

    流程:生成代码 -> AST 校验 -> 回测验证(sharpe>=0 且 max_drawdown<=0.5)
    -> 写入 ``ai/rules/generated_<uuid>.py`` -> 注册到插件管理器。
    """
    await set_tenant_id(session, user.tenant_id)
    service = get_strategy_market_service()
    result = await service.generate_strategy_from_prompt(payload.prompt)
    return GenerateStrategyResponse(
        success=bool(result.get("success")),
        plugin_name=result.get("plugin_name"),
        backtest=dict(result.get("backtest") or {}),
        error=result.get("error"),
    )


@strategy_market_router.post("/list", response_model=ListingFull, status_code=201)
async def list_strategy(
    payload: ListStrategyRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> ListingFull:
    """上架自己的策略(基于真实交易员,需运行 > 30 天且夏普 > 0.5)。"""
    await set_tenant_id(session, user.tenant_id)
    service = get_strategy_market_service()
    try:
        listing = await service.list_strategy(
            owner_tenant_id=user.tenant_id,
            owner_user_id=user.id,
            source_trader_id=payload.source_trader_id,
            name=payload.name,
            description=payload.description,
            price=payload.price,
            monthly_fee=payload.monthly_fee,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=sanitize_error_detail(exc, context="strategy_market.list"),
        )
    return _to_full(listing)


@strategy_market_router.get("/my-listings", response_model=list[ListingFull])
async def my_listings(
    user: User = Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> list[ListingFull]:
    """查询当前租户(作者)名下的全部上架策略(含私有参数)。"""
    await set_tenant_id(session, user.tenant_id)
    service = get_strategy_market_service()
    listings = await service.list_my_listings(user.tenant_id)
    return [_to_full(l) for l in listings]


__all__ = ["strategy_market_router"]
