"""策略市场 ORM 模型:上架策略 / 订阅 / 历史绩效快照。

三张表:

- ``StrategyListing``:上架策略。作者(owner)将其名下一个真实运行中的 AI
  交易员的策略参数与历史绩效公开发布到市场。**全局共享,不纳入 RLS**——
  市场本身是公开浏览的公共目录;作者身份通过 ``owner_tenant_id`` /
  ``owner_user_id`` 记录,``my-listings`` 在应用层按 JWT 租户过滤。绩效
  达标(运行 > 30 天、夏普 > 0.5)方可上架,上架后 ``perf_metrics`` 缓存
  最新绩效供排序与展示。
- ``StrategySubscription``:订阅记录。租户订阅某上架策略,按 ``monthly_fee``
  结算订阅费并按分润比例(默认 80% 作者 / 20% 平台)拆账到 ``owner_revenue``
  / ``platform_revenue``;订阅时复制策略参数到该租户名下新创建的 AI 交易员
  (``trader_id``),实现跟单。**纳入 RLS**(tenant_id 列),租户仅见自己的订阅。
- ``StrategyPerformance``:绩效快照。每日由 ``StrategyMarketService`` 从作者
  交易员的真实 ``Order`` / ``Position`` 聚合计算(累计收益率 / 夏普 / 最大回撤 /
  胜率)落库,前端据此绘制绩效曲线。全局共享(按 listing_id 关联),不纳入 RLS。
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Numeric,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from common.models import Base, _gen_uuid


# ---------------- 枚举 ----------------


class ListingStatus(str, enum.Enum):
    """上架策略生命周期状态。

    - ``pending``:已提交待审核(绩效达标校验通过后置 ``active``);
    - ``active``:在售,可被浏览 / 订阅;
    - ``delisted``:已下架,不再接受新订阅(存量订阅保留)。
    """

    pending = "pending"
    active = "active"
    delisted = "delisted"


class SubscriptionStatus(str, enum.Enum):
    """订阅状态。"""

    active = "active"
    cancelled = "cancelled"


# ---------------- 上架策略 ----------------


class StrategyListing(Base):
    """上架策略(策略市场的目录条目)。

    作者将其名下真实运行中的 AI 交易员(``source_trader_id``)的策略参数与
    历史绩效公开发布。``strategy_type`` 为策略插件名(如 ``grid_strategy`` /
    ``trend_strategy`` / ``arbitrage_strategy``),``params`` 为可复制的策略
    配置 JSON。``perf_metrics`` 为最新绩效缓存(供排序 / 展示),权威绩效
    历史见 ``StrategyPerformance``。

    全局共享表,不纳入 RLS:市场公开浏览;作者归属由 ``owner_tenant_id`` 记录,
    ``my-listings`` 在应用层过滤。
    """

    __tablename__ = "strategy_listings"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    # 作者归属(应用层校验,非 RLS)
    owner_tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 作者上架时所基于的真实交易员(绩效来源)
    source_trader_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("traders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(String(2048), nullable=False, default="")
    # 策略插件名(与 Trader.strategy_plugin 取值一致)
    strategy_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # 可复制的策略配置 JSON(订阅时注入新交易员)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # 最新绩效缓存:{returns, sharpe, max_drawdown, win_rate, run_days, ...}
    perf_metrics: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    subscription_count: Mapped[int] = mapped_column(nullable=False, default=0, index=True)
    # 订阅费:price 为一次性价格(可为 0),monthly_fee 为月费
    price: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0")
    )
    monthly_fee: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0")
    )
    status: Mapped[ListingStatus] = mapped_column(
        Enum(ListingStatus, name="listing_status"),
        default=ListingStatus.pending,
        nullable=False,
        index=True,
    )
    # 是否为系统示范策略(SD-1):True 表示由系统预置的示范策略,非真实交易员上架。
    # 系统策略免分润(monthly_fee=0)、source_trader_id=NULL、perf_metrics 标注
    # backtest=True(回测绩效非实盘)。用户可免费订阅复制为跟单交易员。
    is_system_default: Mapped[bool] = mapped_column(
        nullable=False, server_default=text("false"), default=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        onupdate=text("now()"),
        nullable=False,
    )


# ---------------- 订阅 ----------------


class StrategySubscription(Base):
    """策略订阅记录(含分润结算)。

    租户订阅某上架策略时:按 ``listing.monthly_fee`` 结算订阅费,按分润比例
    (``OWNER_REVENUE_SHARE``)拆为 ``owner_revenue``(作者收入)与
    ``platform_revenue``(平台收入);同时复制策略参数到该租户名下新创建的
    AI 交易员(``trader_id``),实现跟单。

    纳入 RLS(tenant_id 列):租户仅见自己的订阅。
    """

    __tablename__ = "strategy_subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 订阅人(租户内创建跟单交易员的用户)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    listing_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("strategy_listings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 跟单交易员(订阅时复制策略参数新建)
    trader_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("traders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status: Mapped[SubscriptionStatus] = mapped_column(
        Enum(SubscriptionStatus, name="subscription_status"),
        default=SubscriptionStatus.active,
        nullable=False,
        index=True,
    )
    # 本次订阅实付费用(月费 / 一次性)
    fee_paid: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0")
    )
    # 分润:作者收入
    owner_revenue: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0")
    )
    # 分润:平台收入
    platform_revenue: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0")
    )
    subscribed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# ---------------- 绩效快照 ----------------


class StrategyPerformance(Base):
    """策略绩效快照(每日从作者交易员真实交易记录聚合)。

    每日由 ``StrategyMarketService.recompute_performance`` 计算并落库一条:
    累计收益率、年化夏普、最大回撤、胜率。前端按 ``listing_id`` + 时间正序
    绘制绩效曲线。全局共享,不纳入 RLS。
    """

    __tablename__ = "strategy_performances"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    listing_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("strategy_listings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False, index=True
    )
    # 累计收益率(小数,如 0.12 表示 +12%)
    returns: Mapped[float] = mapped_column(nullable=False, default=0.0)
    # 年化夏普比率(无风险利率按 0 近似)
    sharpe: Mapped[float] = mapped_column(nullable=False, default=0.0)
    # 最大回撤(正数小数,如 0.08 表示 -8%)
    max_drawdown: Mapped[float] = mapped_column(nullable=False, default=0.0)
    # 胜率 [0, 1]
    win_rate: Mapped[float] = mapped_column(nullable=False, default=0.0)


__all__ = [
    "ListingStatus",
    "SubscriptionStatus",
    "StrategyListing",
    "StrategySubscription",
    "StrategyPerformance",
]
