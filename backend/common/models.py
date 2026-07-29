"""ORM 模型:多租户 SaaS 表结构。

使用 SQLAlchemy 2.0 Mapped 风格。所有租户表均带 `tenant_id` 外键到 tenants.id,
配合 PostgreSQL Row-Level Security 实现行级隔离。
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


# ---------------- 枚举 ----------------


class Plan(str, enum.Enum):
    """订阅套餐。"""

    free = "free"
    pro = "pro"
    enterprise = "enterprise"


class Role(str, enum.Enum):
    """用户角色。

    super_admin 为系统级管理员(跨租户),可访问 /api/v1/admin/* 全部接口;
    其余为租户内角色(tenant_admin / developer / trader / risk / viewer)。super_admin
    用户仍归属某个租户(tenant_id 非空),但拥有跨租户权限。

    developer(ASO-3.1 新增):开发者角色,可上传插件、调试策略、只读访问审计与
    系统配置;不能管理租户/用户/全局配置。后端通过 ``require_admin_or_developer``
    依赖放行,其余写操作端点仍仅 ``require_admin``。前端通过 ``nav.ts`` 第 6 组
    ``developer`` 菜单组提供专属页面(/dev/plugins /dev/upload /dev/debug
    /dev/backtest /dev/audit)。
    """

    super_admin = "super_admin"
    tenant_admin = "tenant_admin"
    developer = "developer"
    trader = "trader"
    risk = "risk"
    viewer = "viewer"


class Exchange(str, enum.Enum):
    """支持的交易所。

    2026-07-25 修复:此前枚举仅含 6 个交易所,但 ``execution.exchange_matrix.EXCHANGE_MATRIX``
    声明支持 13 个(kraken/kucoin/hyperliquid/bitmex/mexc/htx/coinbase 缺失)。
    connectors 端点返回 13 个,导致前端可选但 API Key 创建报 422 "Input should be ..."
    虚假功能宣称违反"所有宣称功能必须真实可用"硬约束。现已补齐与 EXCHANGE_MATRIX 对齐。

    新增的 7 个交易所中:
    - kraken / htx / mexc / coinbase:主网支持,testnet 无或不稳定(EXCHANGE_MATRIX 已标注)
    - kucoin / bitmex:有 testnet
    - hyperliquid:DEX 永续,testnet api-testnet.hyperliquid.xyz
    """

    binance = "binance"
    okx = "okx"
    bybit = "bybit"
    gate = "gate"
    bitget = "bitget"
    deribit = "deribit"
    # 2026-07-25 补齐:与 EXCHANGE_MATRIX 对齐
    kraken = "kraken"
    kucoin = "kucoin"
    hyperliquid = "hyperliquid"
    bitmex = "bitmex"
    mexc = "mexc"
    htx = "htx"
    coinbase = "coinbase"


class AssetClass(str, enum.Enum):
    """资产类别(为后续扩展股票/外汇预留,本期仅实现 crypto)。"""

    crypto = "crypto"
    stock = "stock"
    forex = "forex"


class TraderTradeType(str, enum.Enum):
    """AI 交易员交易类型。"""

    spot = "spot"
    futures = "futures"
    options = "options"


class TraderRiskLevel(str, enum.Enum):
    """AI 交易员风险等级(决定仓位 / 杠杆上限等)。"""

    low = "low"
    medium = "medium"
    high = "high"
    aggressive = "aggressive"


class TraderStatus(str, enum.Enum):
    """AI 交易员生命周期状态。"""

    created = "created"
    starting = "starting"
    running = "running"
    paused = "paused"
    stopping = "stopping"
    stopped = "stopped"
    error = "error"


class PositionStatus(str, enum.Enum):
    """本地持仓状态。"""

    open = "open"
    closed = "closed"


class PluginSubmissionStatus(str, enum.Enum):
    r"""插件提交审核状态机(ASO-2.2 新增)。

    状态流转:
        pending -> reviewing -> approved -> published
                            \-> rejected
        published -> revoked(撤回)
    - pending:    已上传,待审核员认领
    - reviewing:  审核员已认领,审核中
    - approved:   审核通过,尚未发布(可继续 publish)
    - rejected:   审核拒绝(附 reason)
    - published:  已发布到 PUBLISHED_DIR 并通过 hot_reload 加载
    - revoked:    已撤回(hot_unload + 文件删除)
    """

    pending = "pending"
    reviewing = "reviewing"
    approved = "approved"
    rejected = "rejected"
    published = "published"
    revoked = "revoked"


# ---------------- 基类 ----------------


class Base(DeclarativeBase):
    """所有 ORM 模型基类。"""


def _gen_uuid() -> uuid.UUID:
    """生成 uuid4(默认值用)。"""
    return uuid.uuid4()


# ---------------- 交易对(全币种自动发现,系统级共享) ----------------


class Instrument(Base):
    """交易对抽象(全币种自动发现后落库)。

    每个 exchange 的活跃交易对通过 fetch_markets() 拉取后落库,
    供行情订阅/机会扫描/交易员选交易对使用。系统级数据(无 tenant_id),
    全交易所共享,不纳入 RLS。
    """

    __tablename__ = "instruments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    base: Mapped[str] = mapped_column(String(32), nullable=False)
    quote: Mapped[str] = mapped_column(String(32), nullable=False)
    asset_class: Mapped[AssetClass] = mapped_column(
        Enum(AssetClass, name="asset_class"), default=AssetClass.crypto, nullable=False
    )
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False, index=True)
    is_testnet: Mapped[bool] = mapped_column(default=False, nullable=False, index=True)
    # 交易对类型(spot/swap/future/option),来自 fetch_markets 的 type 字段
    market_type: Mapped[str] = mapped_column(String(16), nullable=False, default="spot")
    # 最小下单量/价格精度等(来自 fetch_markets 的 limits/precision,JSON 字符串)
    limits_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    precision_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("exchange", "symbol", "is_testnet", name="uq_instrument_exch_sym_net"),
    )


# ---------------- 租户 ----------------


class Tenant(Base):
    """租户(顶层实体,无 tenant_id)。"""

    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    plan: Mapped[Plan] = mapped_column(Enum(Plan, name="plan"), default=Plan.free, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


# ---------------- 用户 ----------------


class User(Base):
    """租户用户。"""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[Role] = mapped_column(Enum(Role, name="role"), default=Role.viewer, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    # 显示名称(可选,空则前端回退到 email);通过幂等迁移新增,无需手写 ALTER
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    # 通知语言偏好(zh / en,默认 zh),驱动中英文双语通知渲染
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="zh")
    # 飞书 open_id 绑定(可选,用于飞书机器人身份关联)
    feishu_open_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    # QF-P2-3:邮箱验证 + Google Authenticator TOTP 二步验证
    # email_verified:邮箱是否已验证(注册后默认 False,验证码激活后 True)
    email_verified: Mapped[bool] = mapped_column(default=False, nullable=False, server_default=text("false"))
    # totp_secret:Google Authenticator 共享密钥(Base32,Fernet 加密存储);启用 TOTP 后非空
    totp_secret: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # totp_enabled:是否已启用 TOTP 二步验证(登录时需额外输入 6 位动态码)
    totp_enabled: Mapped[bool] = mapped_column(default=False, nullable=False, server_default=text("false"))
    # QF-RTA-1 真实盘授权(2026-07-26 新增):
    # False(默认)= 仅允许 testnet/demo 交易,True = 允许 is_testnet=False 的真实盘下单。
    # 系统级开关 settings.real_trading_authorized_system=False 时,本字段被强制视为 False。
    # admin 可在「用户管理」页启用某用户的真实盘权限;super_admin 可批量启用。
    # 双重保护:系统开关 + 用户级授权,任一为 False 即拒绝真实盘下单。
    real_trading_authorized: Mapped[bool] = mapped_column(
        default=False, nullable=False, server_default=text("false")
    )
    # QF-P2-4 OAuth 第三方登录(2026-07-26 新增):
    # oauth_provider:第三方登录来源(google / github / wechat / qq / apple);本地账户为 NULL。
    #   同一邮箱可被多个 OAuth 来源绑定(每个 provider+subject 唯一),登录时按 (provider, subject) 查找。
    # oauth_subject:OAuth provider 返回的用户唯一 ID(google=sub / github=id / wechat=openid / qq=openid / apple=sub)。
    # avatar_url:OAuth provider 返回的头像 URL,前端展示用。
    oauth_provider: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    oauth_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # avatar_data:用户手动上传的头像(base64 data URL,≤~1.4MB)。
    # 与 avatar_url 分离:avatar_url 仅存 OAuth provider 外链(512 字符足够);
    # 本地上传的 base64 远超 512,需 TEXT。读取优先级 avatar_data > avatar_url。
    avatar_data: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------------- 订阅 ----------------


class Subscription(Base):
    """租户订阅:定义各资源配额上限。"""

    __tablename__ = "subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plan: Mapped[Plan] = mapped_column(Enum(Plan, name="plan"), default=Plan.free, nullable=False)
    # 套餐模板代码(2026-07-25 新增,新租户注册时按 plan_code 查 PlanTemplate 取配额)。
    # 老租户此列为 NULL,此时回退到 plan 枚举值作为 plan_code 查 PlanTemplate。
    # 不加外键约束(PlanTemplate 行删除时手动把引用置空,避免 ALTER 与 IF NOT EXISTS 语义冲突)。
    plan_code: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    max_traders: Mapped[int] = mapped_column(nullable=False, default=1)
    max_llm_calls_month: Mapped[int] = mapped_column(nullable=False, default=100)
    max_position_usd: Mapped[int] = mapped_column(nullable=False, default=1000)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)


# ---------------- 套餐模板 ----------------


class PlanTemplate(Base):
    """套餐模板(全局共享,管理员可增删改查;新租户按 ``plan_code`` 查本表取配额)。

    与 ``Plan`` 枚举共存(向后兼容):
    - 老租户:``Subscription.plan`` 仍存 Plan 枚举值(free/pro/enterprise);
    - 新租户:注册时按 ``plan_code`` 查本表,取 ``max_traders``/``max_llm_calls_month``/
      ``max_position_usd``/``features`` 写入 ``Subscription``。
    - 不纳入 RLS(全局表),管理员可见全部;``code`` 全系统唯一,创建后不可改
      (避免破坏已订阅租户的引用)。
    """

    __tablename__ = "plan_templates"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    # 套餐唯一代码(如 free/pro/enterprise/team),创建后不可改
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    name_en: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default=""
    )
    description: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    # 月费(USD);Numeric(10,2) 精度足够覆盖 0~99999999.99
    price_monthly: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("0"), server_default="0"
    )
    max_traders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    max_llm_calls_month: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default="100"
    )
    max_position_usd: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1000, server_default="1000"
    )
    # 功能开关 JSONB(如 strategy_market/options/futures)
    features: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# ---------------- API Key 托管 ----------------


class ApiKey(Base):
    """交易所 API Key 密文托管记录。"""

    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    exchange: Mapped[Exchange] = mapped_column(
        Enum(Exchange, name="exchange"), nullable=False
    )
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    # 三个字段均以 Fernet 密文存储,绝不出明文
    encrypted_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    encrypted_secret: Mapped[str] = mapped_column(String(1024), nullable=False)
    encrypted_passphrase: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # 权限位:spot/futures/options/withdraw( withdraw 默认禁用)
    permissions: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {"spot": True, "futures": False, "options": False, "withdraw": False},
    )
    is_testnet: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    # solo-019 S-6(2026-07-27):GhostPatrol 巡检完成时间戳(无论是否发现差异均更新)。
    # 用途:与 ReconciliationLog.detected_at(仅发现差异时写入)区分 3 种语义:
    #   - last_patrol_at IS NULL         → 从未巡检(账户从未被 GhostPatrol 扫描过)
    #   - last_patrol_at 有值 + 无 diff log → 巡检无差异(上次巡检一切对账正常)
    #   - last_patrol_at 有值 + 有 diff log → 有差异(上次巡检发现了 phantom/missing 等)
    # 此前无该字段时,前端无法区分"从未巡检"与"巡检无差异",均显示"从未"。
    last_patrol_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# ---------------- 审计日志 ----------------


class AuditLog(Base):
    """审计日志(所有敏感操作落库)。"""

    __tablename__ = "audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


# ---------------- 风控配置 ----------------


class RiskConfig(Base):
    """租户风控规则配置(租户级,可选交易员级覆盖)。

    ``trader_id`` 为空表示租户级默认配置;非空表示该交易员的覆盖配置
    (运行期与租户级合并,交易员级优先)。``config`` 为 JSON,结构由风控
    引擎定义(max_exposure_usd / max_single_loss_usd / max_drawdown_pct /
    leverage_limit / symbol_whitelist / circuit_breaker_* 等)。
    """

    __tablename__ = "risk_configs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trader_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("traders.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        onupdate=text("now()"),
        nullable=False,
    )


# ---------------- 订单 ----------------


class Order(Base):
    """订单记录:下单、成交、对账的本地持久化(多租户)。

    业务枚举(trade_type / side / order_type / status)以字符串值存储,枚举定义
    位于 execution 层(exchange_adapter / order_manager),避免 common 反向依赖
    execution 产生循环导入。client_order_id 为幂等键,建唯一索引。
    """

    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trader_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    exchange: Mapped[Exchange] = mapped_column(
        Enum(Exchange, name="exchange"), nullable=False
    )
    # 订单所属网络:testnet / mainnet,对账时用于选择正确连接
    is_testnet: Mapped[bool] = mapped_column(default=False, nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # 业务枚举存字符串值:spot/futures/options | buy/sell | market/limit
    trade_type: Mapped[str] = mapped_column(String(16), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    order_type: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(36, 18), nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric(36, 18), nullable=True)
    client_order_id: Mapped[str] = mapped_column(
        String(128), nullable=False, unique=True, index=True
    )
    exchange_order_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending", index=True)
    filled_amount: Mapped[Decimal] = mapped_column(
        Numeric(36, 18), nullable=False, default=Decimal("0")
    )
    avg_price: Mapped[Decimal | None] = mapped_column(Numeric(36, 18), nullable=True)
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        onupdate=text("now()"),
        nullable=False,
    )


# 所有需要 RLS 保护的租户表(含 tenant_id 列)
TENANT_TABLES: tuple[str, ...] = (
    "users",
    "subscriptions",
    "api_keys",
    "audit_logs",
    "orders",
    "traders",
    "decision_logs",
    "positions",
    "risk_configs",
    "notifications",
    "feishu_bindings",
    "notification_preferences",
    "notification_delivery_logs",
    "opportunity_logs",
    "strategy_subscriptions",
    "evolution_logs",
    "strategy_versions",
    "trade_history",
    # SEC-2(2026-07-27):backtest_records 全部查询路径(backtest/routes.py 创建 L692 /
    # 列表 L1109)均已先 set_tenant_id,纳入 RLS 安全;模型定义在 backtest/routes.py。
    "backtest_records",
    # SEC-2②(2026-07-27 批2续):以下 4 表 tenant_id NOT NULL,此前未纳入(名单漂移)。
    # 当前应用以超级用户 cc 连库,RLS 恒被绕过,纳入仅修正"名单↔实际策略"一致性,
    # 运行时零行为变化。**ADR-005 切换非超级用户角色前,必须先给这些表的查询路径
    # 补 set_tenant_id**(reconciliation:positions/routes.py+ghost_patrol.py+
    # admin/routers/reconciliation.py;strategy_memories:ai/tradingagents_service/
    # memory_adapter.py+ai/evolution/orchestrator.py+ai/routes.py;telegram_bindings:
    # telegram/{binding,routes,command_router,webhook}.py;tenant_plugin_installations:
    # plugins/routes.py),否则切角后这些表将查询不到数据。
    "reconciliation_logs",
    "strategy_memories",
    "telegram_bindings",
    "tenant_plugin_installations",
)


# ---------------- 行情 K 线(TimescaleDB hypertable) ----------------


class KlineRecord(Base):
    """K 线历史记录(TimescaleDB hypertable,以 open_time 毫秒整数为时间维度)。

    此表为全局共享行情数据,不含 tenant_id,不纳入 RLS。
    建表后需执行 `create_kline_hypertable` 将其转为 hypertable。
    主键 (exchange, symbol, timeframe, open_time) 兼作唯一约束,支持 upsert 去重。
    """

    __tablename__ = "kline_records"

    exchange: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    open_time: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    open: Mapped[float] = mapped_column(nullable=False)
    high: Mapped[float] = mapped_column(nullable=False)
    low: Mapped[float] = mapped_column(nullable=False)
    close: Mapped[float] = mapped_column(nullable=False)
    volume: Mapped[float] = mapped_column(nullable=False)


# ---------------- AI 交易员 ----------------


class Trader(Base):
    """AI 交易员(AI 交易员引擎的核心实体)。

    一个 Trader 绑定一个交易所 + 交易类型 + 一组交易对,运行一套策略插件 +
    AI 引擎插件,在独立 asyncio 协程中执行决策循环。多租户隔离:每条记录
    带 tenant_id,受 RLS 保护;多实例并行:每个 Trader 由 TraderEngine 分配
    独立 worker 协程与行情订阅。
    """

    __tablename__ = "traders"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    exchange: Mapped[Exchange] = mapped_column(
        Enum(Exchange, name="exchange"), nullable=False
    )
    trade_type: Mapped[TraderTradeType] = mapped_column(
        Enum(TraderTradeType, name="trader_trade_type"), nullable=False
    )
    # 交易对列表(JSONB 数组,如 ["BTC/USDT", "ETH/USDT"])
    symbols: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    strategy_plugin: Mapped[str] = mapped_column(String(64), nullable=False)
    ai_engine_plugin: Mapped[str | None] = mapped_column(String(64), nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 2026-07-25:三模型按用途拆分(decision=低延迟决策 / analysis=深度推理 /
    # evolution=策略进化长上下文)。向后兼容:旧数据为 NULL,回退到 llm_model。
    decision_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    analysis_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evolution_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 2026-07-25:绑定的用户 API Key(取代旧版按租户+交易所+testnet 取最新)。
    # SET NULL:删除 Key 时不级联删除交易员,仅置空(交易员需重新绑定 Key 才能启动)。
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_keys.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    risk_level: Mapped[TraderRiskLevel] = mapped_column(
        Enum(TraderRiskLevel, name="trader_risk_level"),
        default=TraderRiskLevel.medium,
        nullable=False,
    )
    # 分配给该交易员的资金上限(USD),用于风控与仓位计算
    capital_usd: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0")
    )
    status: Mapped[TraderStatus] = mapped_column(
        Enum(TraderStatus, name="trader_status"),
        default=TraderStatus.created,
        nullable=False,
        index=True,
    )
    # 运行期配置:策略参数 / AI 引擎参数 / 订阅周期等
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        onupdate=text("now()"),
        nullable=False,
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    stopped_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# ---------------- AI 决策日志 ----------------


class DecisionLog(Base):
    """AI 决策日志(每次决策落库审计)。

    记录交易员每次决策的完整上下文:模型、prompt 摘要、决策 JSON、延迟、token
    用量。用于事后复盘、合规审计、策略迭代评估。decision_json 字段结构与
    ``Decision`` dataclass 对齐。
    """

    __tablename__ = "decision_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trader_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("traders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False, index=True
    )
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_summary: Mapped[str] = mapped_column(String(2048), nullable=False)
    # 决策详情:action / symbol / side / amount / price / take_profit /
    # stop_loss / confidence / reason
    decision_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    latency_ms: Mapped[int] = mapped_column(nullable=False, default=0)
    token_usage: Mapped[int] = mapped_column(nullable=False, default=0)


# ---------------- 本地持仓 ----------------


class Position(Base):
    """本地持仓记录(交易员维度的持仓追踪)。

    与交易所 ``Position``(execution 层 pydantic 模型)区别:此为持久化 ORM 模型,
    记录交易员开仓 / 平仓历史与当前持仓。``is_ghost`` 标记幽灵持仓:指策略认为
    应持有但交易所未实际成交的"虚拟"持仓(用于网格 / DCA 等需追踪网格节点的场景)。
    """

    __tablename__ = "positions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trader_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("traders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    exchange: Mapped[Exchange] = mapped_column(
        Enum(Exchange, name="exchange"), nullable=False
    )
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    trade_type: Mapped[TraderTradeType] = mapped_column(
        Enum(TraderTradeType, name="trader_trade_type"), nullable=False
    )
    # 持仓方向:long / short / flat
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(36, 18), nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(Numeric(36, 18), nullable=False)
    current_price: Mapped[Decimal | None] = mapped_column(Numeric(36, 18), nullable=True)
    unrealized_pnl: Mapped[Decimal] = mapped_column(
        Numeric(36, 18), nullable=False, default=Decimal("0")
    )
    realized_pnl: Mapped[Decimal] = mapped_column(
        Numeric(36, 18), nullable=False, default=Decimal("0")
    )
    leverage: Mapped[int] = mapped_column(nullable=False, default=1)
    margin: Mapped[Decimal | None] = mapped_column(Numeric(36, 18), nullable=True)
    liquidation_price: Mapped[Decimal | None] = mapped_column(
        Numeric(36, 18), nullable=True
    )
    status: Mapped[PositionStatus] = mapped_column(
        Enum(PositionStatus, name="position_status"),
        default=PositionStatus.open,
        nullable=False,
        index=True,
    )
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 幽灵持仓:策略逻辑持仓但交易所未实际成交(网格 / DPA 节点标记)
    is_ghost: Mapped[bool] = mapped_column(default=False, nullable=False)
    exchange_order_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, index=True
    )
    # ---- 持仓保护(止盈止损)持久化(solo-006 续:修改止盈止损)----
    # PositionGuard.attach_protection 成功后回写,供前端展示与在线修改。
    # protection_mode: native / local_degraded / skipped / null(未挂保护)
    stop_loss_price: Mapped[Decimal | None] = mapped_column(
        Numeric(36, 18), nullable=True
    )
    take_profit_price: Mapped[Decimal | None] = mapped_column(
        Numeric(36, 18), nullable=True
    )
    protection_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 原生条件单订单号(撤改时用);本地降级模式为 None
    sl_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tp_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)


# ---------------- 对账日志(solo-019 S-3) ----------------


class ReconciliationLog(Base):
    """持仓对账日志(solo-019 S-3,2026-07-26)。

    由 ``PositionReconciler``(实为扩展后的 ``GhostPatrol`` 巡检循环)周期写入,
    记录每次发现的本地产物 vs 交易所真实状态差异。S-5 admin 对账中心页消费。

    核心字段:
    - ``kind``:差异类型(phantom_position / missing_position / amount_mismatch
      / side_mismatch / phantom_order / missing_order)。
    - ``trade_type``:futures / spot / options(2026-07-26 S-3 新增 spot 巡检分支
      之前的 GhostPatrol 仅覆盖 futures,spot 持仓永远不会被对账清理,导致
      用户报告"系统显示持仓但交易所无"的 phantom)。
    - ``resolved_at`` + ``resolution``:处理结果(null=未处理 / marked_closed
      / amount_updated / taken_over / skipped)。
    """

    __tablename__ = "reconciliation_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    exchange: Mapped[Exchange] = mapped_column(
        Enum(Exchange, name="exchange"), nullable=False
    )
    is_testnet: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    trade_type: Mapped[TraderTradeType] = mapped_column(
        Enum(TraderTradeType, name="trader_trade_type"), nullable=False
    )
    # 差异类型:phantom_position(本地有交易所无)/ missing_position(交易所有本地无)
    # / amount_mismatch / side_mismatch / phantom_order / missing_order
    kind: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False, default="flat")
    local_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(36, 18), nullable=True
    )
    remote_amount: Mapped[Decimal | None] = mapped_column(
        Numeric(36, 18), nullable=True
    )
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False, index=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 处理结果:null=未处理 / marked_closed / amount_updated / taken_over / skipped
    resolution: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 关联的 Position 行 id(若适用,便于回查被清理的 phantom 行)
    position_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    # 关联的交易员(若本地 Position 行有 trader_id)
    trader_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )


# ---------------- 通知(站内信) ----------------


class Notification(Base):
    """站内信:通知事件总线分发的站内通道持久化记录。

    每条记录对应一次面向某用户的通知,含类型 / 标题 / 内容 / 语言 / 已读标记。
    由 ``InAppNotifier`` 写入,前端通过通知接口拉取与标记已读。
    """

    __tablename__ = "notifications"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 事件类型:trade_open / trade_close / take_profit / stop_loss /
    # risk_circuit_break / margin_call / liquidation_warning /
    # ghost_position / exception_recovery / system_status
    type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    content: Mapped[str] = mapped_column(String(4096), nullable=False)
    lang: Mapped[str] = mapped_column(String(8), nullable=False, default="zh")
    is_read: Mapped[bool] = mapped_column(default=False, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


# ---------------- 飞书绑定 ----------------


class FeishuBinding(Base):
    """飞书 open_id ↔ 租户 / 用户绑定记录。

    用户在飞书侧发送 "绑定 <access_token>" 后,webhook 校验 JWT 并落库该绑定,
    后续飞书指令凭 open_id 反查 tenant_id / user_id 进行鉴权与租户上下文设置。
    一个 open_id 仅绑定一个用户(唯一索引)。
    """

    __tablename__ = "feishu_bindings"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    open_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class TelegramBinding(Base):
    """Telegram chat_id ↔ 租户 / 用户绑定记录(对等 FeishuBinding)。

    用户在 Telegram 侧向机器人发送 "绑定 <access_token>" 后,webhook 校验 JWT 并
    落库该绑定,后续 Telegram 指令凭 chat_id 反查 tenant_id / user_id 进行鉴权与
    租户上下文设置。一个 chat_id 仅绑定一个用户(唯一索引)。
    """

    __tablename__ = "telegram_bindings"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Telegram chat_id 可为负数(群组),用 String 存储
    chat_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


# ---------------- 通知偏好 ----------------


class NotificationPreference(Base):
    """用户通知偏好:启用的通道及对应地址。

    channels_config 结构示例:
        {
          "in_app": {"enabled": true},
          "email": {"enabled": true, "address": "user@example.com"},
          "feishu": {"enabled": false, "address": "ou_xxxxx"},
          "telegram": {"enabled": false, "address": "123456789"},
          "webhook": {"enabled": false, "address": "https://example.com/hook"}
        }
    语言偏好存于 ``User.language``,此处仅管通道。每个用户一行(唯一 user_id)。
    """

    __tablename__ = "notification_preferences"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    channels_config: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {
            "in_app": {"enabled": True},
            "email": {"enabled": False},
            "feishu": {"enabled": False},
            "telegram": {"enabled": False},
            "webhook": {"enabled": False},
        },
    )
    event_types: Mapped[dict[str, bool]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {},
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        onupdate=text("now()"),
        nullable=False,
    )


# ---------------- 用户自定义配置 ----------------


class UserConfig(Base):
    """用户自定义配置(模型 Key 偏好 / 交易偏好 / 策略参数覆盖 / 通知偏好)。

    每用户一行(``user_id`` 唯一),用户级数据(无 ``tenant_id``,不纳入 RLS):
    所有读写均经 ``get_current_user`` 鉴权后按 ``user_id`` 过滤,天然隔离。
    ``model_config`` 内的用户模型 Key 以 Fernet 密文存储,绝不出明文。
    """

    __tablename__ = "user_configs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    # 模型配置:用户自定义模型 API Key(Fernet 密文)与默认模型选择
    # 结构:{"model_keys": {"<provider>": "<fernet_ciphertext>"},
    #        "default_models": {"core_decision": "...", "core_analysis": "...", "core_evolution": "..."}}
    model_config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=lambda: {}
    )
    # 交易偏好:默认杠杆 / 默认止损止盈 / 默认仓位大小
    trading_preferences: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {
            "default_leverage": 1,
            "default_stop_loss_pct": 0.05,
            "default_take_profit_pct": 0.10,
            "default_position_size_usd": 100,
        },
    )
    # 策略参数覆盖:全局策略参数覆盖(如 max_positions / amount_per_position_usd /
    # analysis_interval_sec),由策略引擎在加载用户配置时合并到默认参数上
    strategy_overrides: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=lambda: {}
    )
    # 通知偏好:event_types(订阅的事件类型)/ channels(启用的通知渠道)
    notification_preferences: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {
            "event_types": [
                "trade.open",
                "trade.close",
                "trader.start",
                "trader.stop",
            ],
            "channels": ["in_app"],
        },
    )
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="zh")
    # UI 主题偏好(2026-07-29):与前端 lib/themes 主题名对齐(dark-trader/midnight/carbon),
    # 持久化到后端实现跨设备同步;前端 localStorage 仍是首屏渲染的即时来源,
    # 后端值在登录后覆盖 localStorage(以后端为准,避免换设备主题漂移)。
    theme: Mapped[str] = mapped_column(String(32), nullable=False, default="dark-trader")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        onupdate=text("now()"),
        nullable=False,
    )


# ---------------- 通知投递日志 ----------------


class NotificationDeliveryLog(Base):
    """通知投递日志:记录每条通知在各通道的送达状态(成功 / 失败 / 重试中)。

    每条记录对应一次面向某用户某通道的投递尝试结果(最终态),由
    ``NotificationBus._dispatch_with_retry`` 在重试结束后写入,供
    ``GET /api/v1/notifications/history`` 查询各通道送达状态。
    """

    __tablename__ = "notification_delivery_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 归一化事件类型(下划线形式,如 trade_open)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    # 通道标识(in_app/email/feishu/dingtalk/wechat_work/telegram/discord/
    # slack/webhook/sms/bark/pushover/pushbullet/gotify)
    channel: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # 送达状态:success / failed / retrying
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    # 尝试次数(含首次,1~3)
    attempts: Mapped[int] = mapped_column(nullable=False, default=1)
    # 失败原因(成功时为空)
    error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False, index=True
    )


# ---------------- 机会扫描 ----------------


class Opportunity(Base):
    """机会扫描信号(系统级,全交易所全币种 7x24 扫描产物)。

    全局共享,不含 tenant_id,不纳入 RLS:机会是面向全市场的公共情报,
    所有租户均可在机会列表中浏览(订阅/触发决策时按租户隔离落到
    ``OpportunityLog``)。每条机会记录信号类型 / 交易所 / 交易对 / 方向 /
    评分 / 置信度 / 详情 / 状态 / 过期时间,由 ``OpportunityScanner`` 生成,
    ``OpportunityDispatcher`` 消费。

    ``exchange`` 对跨所套利(ARB_SIGNAL)为空,实际买卖交易所写入
    ``detail.buy_exchange`` / ``detail.sell_exchange``。
    """

    __tablename__ = "opportunities"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    # 信号类型:TREND_SIGNAL / ARB_SIGNAL / MAKING_SIGNAL / VOL_SIGNAL
    signal_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    # 交易所(单所信号填写;跨所套利为空)
    exchange: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # 方向:long / short / flat / arb(套利双边)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    # 评分 [0, 100],综合置信度 / 价差 / 波动等
    score: Mapped[float] = mapped_column(nullable=False, default=0.0)
    confidence: Mapped[float] = mapped_column(nullable=False, default=0.0)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # 状态:open / dispatched / expired / dismissed
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False, index=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )


class OpportunityLog(Base):
    """机会调度日志(每次机会触发交易员决策的记录,租户隔离)。

    记录机会 ID / 租户 / 交易员 / 动作 / 是否成功调度 / 详情。租户隔离:
    每个租户只能看到自己触发的调度记录(纳入 RLS)。``action`` 取值:
    ``dispatched``(成功触发交易员)/ ``no_match``(无匹配交易员)/
    ``failed``(触发异常)/ ``manual``(手动触发)。
    """

    __tablename__ = "opportunity_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trader_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("traders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    opportunity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("opportunities.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    signal_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    dispatched: Mapped[bool] = mapped_column(default=False, nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False, index=True
    )


# ---------------- 策略自进化(RL / GA / 反思)----------------


class EvolutionLog(Base):
    """策略进化日志:记录每次 RL 微调 / GA 寻优 / LLM 反思的进化事件。

    一条记录对应一次进化尝试(训练 / 寻优 / 反思聚合),记录前后绩效指标、
    验证状态与是否被推广上线。``type`` 取值:``rl``(强化学习)/ ``ga``
    (遗传算法)/ ``reflection``(LLM 反思聚合)。``status`` 取值:
    ``pending`` / ``validated`` / ``promoted`` / ``rejected`` / ``rolled_back``。
    """

    __tablename__ = "evolution_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trader_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("traders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # 进化类型:rl / ga / reflection
    type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    # 前后绩效指标(夏普 / 最大回撤 / 年化收益 / 胜率 等),JSONB
    before_metrics: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    after_metrics: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    # 状态:pending / validated / promoted / rejected / rolled_back
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", index=True
    )
    approved: Mapped[bool] = mapped_column(default=False, nullable=False)
    # 详情:训练参数 / 寻优空间 / 反思结论摘要等(审计与复盘)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False, index=True
    )


class StrategyVersion(Base):
    """策略版本记录:RL 模型快照 / GA 寻优参数集的版本化管理。

    每次进化产出一个新的 ``StrategyVersion``(含参数或模型路径),经回测验证
    后可被推广上线(``status=promoted``),绩效不达标可回滚(``rolled_back``)。
    ``strategy_id`` 为策略标识(插件名或 trader_id 字符串),不强制外键以兼容
    多种来源(策略插件参数寻优 / RL 模型版本)。灰度流量比例存于 ``detail``。
    """

    __tablename__ = "strategy_versions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 策略标识:策略插件名(如 trend_strategy)或 trader_id 字符串
    strategy_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    # 版本号(单调递增,同一 strategy_id 下)
    version: Mapped[int] = mapped_column(nullable=False)
    # 参数集(GA 寻优结果)或 RL 训练超参,JSONB
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # RL 模型存盘路径(相对 backend 根);GA 参数寻优时为空
    model_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 状态:draft / validated / canary / promoted / rolled_back
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="draft", index=True
    )
    promoted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 绩效指标(验证回测的夏普 / 回撤 / 年化等)+ 灰度配置(canary_pct 等)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False, index=True
    )


# ---------------- 行情 K 线(全量持久化,支持历史回溯) ----------------


class TickerSnapshot(Base):
    """全币种实时行情快照(2026-07-25 集成)。

    每个交易所每个 symbol 一行(upsert),保存最新 ticker:
    last/bid/ask/24h 涨跌幅/24h 成交量。``AllTickersPoller`` 调
    ``fetch_tickers()``(一次拉全所全币对)周期刷新。系统级共享(无 tenant)。
    热力图 / 市场页 / 首页市场总览均读此表,获得"所有交易所所有币对实时数据"。
    """

    __tablename__ = "ticker_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    last_price: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    bid: Mapped[float | None] = mapped_column(Float, nullable=True)
    ask: Mapped[float | None] = mapped_column(Float, nullable=True)
    high_24h: Mapped[float | None] = mapped_column(Float, nullable=True)
    low_24h: Mapped[float | None] = mapped_column(Float, nullable=True)
    change_pct_24h: Mapped[float | None] = mapped_column(Float, nullable=True)
    volume_24h: Mapped[float | None] = mapped_column(Float, nullable=True)
    quote_volume_24h: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=False,
        index=True,
    )

    __table_args__ = (
        UniqueConstraint(
            "exchange", "symbol", name="uq_ticker_exch_sym"
        ),
    )


class Kline(Base):
    """K线行情数据(全量持久化,支持历史回溯)。

    每个 exchange+symbol+timeframe+timestamp 唯一,upsert 防重。
    系统级共享数据(无 tenant_id,不纳入 RLS)。
    """

    __tablename__ = "klines"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    open_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    close_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "exchange", "symbol", "timeframe", "open_time",
            name="uq_kline_exch_sym_tf_time",
        ),
    )


# ---------------- 交易所交易历史(计算现货成本基础与真实已实现盈亏) ----------------


class TradeHistory(Base):
    """交易所交易历史(用于计算现货成本基础和真实已实现盈亏)。

    从 exchange.fetch_my_trades() 拉取,每个 exchange+trade_id 唯一。
    租户级数据(含 tenant_id,受 RLS 保护)。
    """

    __tablename__ = "trade_history"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    trade_id: Mapped[str] = mapped_column(String(128), nullable=False)
    order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    side: Mapped[str] = mapped_column(String(8), nullable=False)  # buy/sell
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    fee: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    fee_currency: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cost: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    is_testnet: Mapped[bool] = mapped_column(default=False, nullable=False, index=True)

    __table_args__ = (
        UniqueConstraint("exchange", "trade_id", "is_testnet", name="uq_trade_hist_exch_tid"),
    )


# ---------------- 数据清洗日志 ----------------


class DataQualityLog(Base):
    """数据清洗日志(记录清洗结果和脏数据告警)。

    每次 DataCleaner 清洗后由 TraderEngine 落库一条记录,含质量评分 / 异常点数 /
    插值点数 / 是否低质量 / 异常明细(JSON)。供前端数据质量看板展示与脏数据追溯。
    ``tenant_id`` 可空(系统级清洗无租户上下文时为 None),路由层按租户显式过滤。
    """

    __tablename__ = "data_quality_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=True, index=True,
    )
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False, default="1m")
    quality_score: Mapped[float] = mapped_column(Float, nullable=False)
    anomaly_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    interpolated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_low_quality: Mapped[bool] = mapped_column(default=False, nullable=False, index=True)
    anomalies_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


# ---------------- 策略记忆(决策反思 + 实现收益反哺进化闭环) ----------------


class StrategyMemory(Base):
    """策略记忆:决策反思 + 实现收益 + Alpha,反哺后续决策形成进化闭环。

    每次决策完成后,拉取对应持仓的实现收益(realized_pnl)与 alpha,生成简短反思
    段落落库;Portfolio Manager 在下次决策时注入最近若干条反思文本作为上下文,
    使策略具备跨决策的记忆与自我进化能力。``decision_id`` 软关联触发该反思的
    ``DecisionLog``(删除决策时置空而非级联),``trader_id`` 关联 ``users`` 表。
    """

    __tablename__ = "strategy_memories"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    trader_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    decision_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("decision_logs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    rating: Mapped[str] = mapped_column(String(32), nullable=False)
    reflection: Mapped[str] = mapped_column(Text, nullable=False, default="")
    realized_pnl: Mapped[Decimal | None] = mapped_column(
        Numeric(18, 8), nullable=True
    )
    alpha: Mapped[Decimal | None] = mapped_column(Numeric(18, 8), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


# ---------------- LLM 调用用量日志(SC-12) ----------------


class LLMCallLog(Base):
    """LLM 调用用量增量日志(SC-12)。

    由 ``usage.recorder`` 后台任务定期(默认 60s)快照 prometheus 累计指标,
    计算与上次快照的增量后写入本表,供 tokens / billing 页展示历史趋势。

    非侵入式设计:不修改 ``ai/agents/model_router.py``(solo 任务保护区),
    仅读取其已写入的 ``ai/agents/metrics.py`` prometheus 指标。

    tenant_id 可空:prometheus 指标标签不含租户维度,系统级聚合;未来扩展
    租户维度时可在 model_router 注入 tenant 标签后回填。

    每行代表一个 (model, task_type, status) 组合在一个快照周期内的增量。
    """

    __tablename__ = "llm_call_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    # 租户(可空,系统级聚合;prometheus 无 tenant 标签)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    model: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="success")
    calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 增量周期内的平均延迟(毫秒);由 latency 直方图 sum/count 推导
    avg_latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ratelimited: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 成本估算(美元)= (prompt+completion tokens) / 1e6 * settings.llm_cost_per_1m_tokens
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(14, 6), nullable=False, default=Decimal("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False, index=True
    )


# ---------------- 新闻数据(全量持久化,2026-07-25 集成) ----------------


class NewsArticle(Base):
    """加密货币新闻文章(全量持久化,支持历史回溯与情绪分析)。

    ``NewsPoller`` 周期性从免费新闻源(CryptoCompare News API / CryptoPanic RSS /
    CoinGecko)拉取最新文章,按 ``source + url`` 去重 upsert。系统级共享(无 tenant_id,
    不纳入 RLS)—— 新闻是公共信息。

    供前端新闻流页面展示,以及 ``build_context`` 注入 ``news_data`` 字段供 AI 决策参考
    (替代原 ``news_data = []`` 空占位)。
    """

    __tablename__ = "news_articles"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    # 来源标识(cryptocompare / cryptopanic / coingecko / rss)
    source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # 原文链接(去重幂等键)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 关联币种(可空,新闻未必针对单一币种;BTC/ETH/... 或空表示市场综述)
    symbol: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # 作者 / 原始来源域名
    author: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # 分类标签(JSONB 数组,如 ["regulation","market","defi"])
    tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    # 情绪评分(-1.0 极度恐慌 ~ +1.0 极度贪婪;由 LLM 异步打分,初始 0)
    sentiment_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    sentiment_label: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 原始发布时间(从源 API 解析;入库时间用 published_on)
    published_on: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=False,
        index=True,
    )

    __table_args__ = (
        UniqueConstraint("source", "url", name="uq_news_source_url"),
    )


# ---------------- 链上数据(全量持久化,2026-07-25 集成) ----------------


class OnChainSnapshot(Base):
    """链上指标快照(全量持久化,支持历史回溯与鲸鱼转账追踪)。

    ``OnChainPoller`` 周期性调用 ``common.onchain.get_onchain_metrics`` +
    ``get_whale_transfers`` 拉取链上数据,按 ``chain + symbol + timestamp`` 去重 upsert。
    系级共享(无 tenant_id)—— 链上数据是公共链上状态。

    供前端链上数据页面展示,以及 ``build_context`` 注入 ``onchain_data`` 字段供 AI 决策
    (替代原 ``onchain_data = {}`` 占位)。鲸鱼转账单独存 ``whale_transfers`` 表。
    """

    __tablename__ = "onchain_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    # 链标识(ethereum / bsc / polygon / arbitrum)
    chain: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # 关联币种(用于决策映射;BTC/ETH/USDT/...)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # 最新区块号
    block_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 当前 gas 价格(Gwei)
    gas_price_gwei: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 回看窗口内交易数估算
    tx_count_estimate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 回看窗口内活跃地址数估算
    active_addresses: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 鲸鱼转账数(回看窗口内,USD 阈值以上的大额转账)
    whale_transfer_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 鲸鱼净流入交易所 USD(正数=流入交易所,看跌信号;负数=流出,看涨信号)
    whale_net_flow_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 原始 JSON(完整指标,供前端展开)
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    snapshot_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=False,
        index=True,
    )


class WhaleTransfer(Base):
    """链上大额转账记录(鲸鱼转账,辅助决策)。

    ``OnChainPoller`` 拉取 ``get_whale_transfers`` 返回的每条转账单独落库,
    按 ``chain + tx_hash`` 去重。供前端鲸鱼转账页面展示与 AI 决策参考。
    """

    __tablename__ = "whale_transfers"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    chain: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    tx_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    from_addr: Mapped[str | None] = mapped_column(String(64), nullable=True)
    to_addr: Mapped[str | None] = mapped_column(String(64), nullable=True)
    value: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    value_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    block_number: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint("chain", "tx_hash", name="uq_whale_chain_tx"),
    )


# ---------------- 租户插件安装记录(QF-P0-2:持久化插件安装/启用/配置) ----------------


class TenantPluginInstallation(Base):
    """租户插件安装记录(持久化哪些插件被哪些租户安装/启用,含运行配置)。

    QF-P0-2:前端 ``install`` / ``enabled`` / ``config`` 调用持久化到本表,
    应用启动时读取 ``enabled=True`` 记录,重新加载对应插件实例并应用保存的配置,
    使插件安装状态与自定义配置在服务重启后可恢复。

    设计说明:
    - ``PluginManager`` 为全局共享单例(一个插件名对应一个运行实例),
      本表用于记录各租户的"已安装/启用/配置"偏好,供前端市场页展示与跨重启恢复。
    - 不纳入 ``TENANT_TABLES``:启动时需跨租户查询全部安装记录以重建插件实例,
      RLS 会导致启动查询被默认拒绝;路由层手动按 ``user.tenant_id`` 过滤实现隔离。
    """

    __tablename__ = "tenant_plugin_installations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id"), nullable=False, index=True
    )
    plugin_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    installed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )
    # ASO-4.1:租户当前安装的插件版本(对应 PluginSubmission.version)。
    # 为 None 表示未指定版本(回退到 PluginManager 当前加载的实例版本)。
    version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        onupdate=text("now()"),
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "plugin_name", name="uq_tenant_plugin"),
    )


# ---------------- 插件提交审核记录(ASO-2.2:插件上传 / 审核 / 发布工作流) ----------------


class PluginSubmission(Base):
    """插件提交审核记录(全局共享,跨租户查询)。

    ASO-2.2 实现插件上传→审核→发布→撤回的完整工作流。

    设计说明:
    - 不纳入 ``TENANT_TABLES``:审核记录跨租户可查,管理员可见全部,
      开发者(Phase 3)仅可见本人提交(路由层按 ``author_id`` 过滤)。
    - 文件隔离:上传文件先写入 ``REVIEW_DIR``(隔离,不进入 sys.path),
      审核通过后复制到 ``PUBLISHED_DIR`` 并通过 ``PluginManager.hot_reload`` 加载。
    - 静态扫描:上传时 AST 解析提取 ``PluginMetadata``(name/version/type/
      config_schema/dependencies),供前端审核页预览与配置 UI 渲染。
    - 版本管理:同一 (name, version) 唯一约束,防止重复发布;
      同 name 不同 version 共存(Phase 4 市场版本切换)。
    """

    __tablename__ = "plugin_submissions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    # ---- 插件元信息(AST 提取,审核员预览)----
    name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    author_display: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    dependencies: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    config_schema: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    # solo-017(2026-07-26):插件自定义 UI 视图声明(AST 提取)。
    # 结构见 PluginMetadata.ui_manifest 注释。前端 PluginUIRenderer 据此渲染非配置表单 UI。
    ui_manifest: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    # solo-017(2026-07-26):zip 包元信息(package_type/main_module/files)。
    # .py 单文件上传时为空 dict;zip 上传时记录包结构,审核/发布/撤回时按此处理整个目录。
    package_info: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    # ---- 提交人(开发者 / 管理员)----
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author_email: Mapped[str] = mapped_column(String(255), nullable=False)
    # ---- 文件信息 ----
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # ---- 审核备注 ----
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reviewer_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # ---- 状态机 ----
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", index=True
    )
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=False,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # 审核通过并发布后,记录 hot_reload 加载返回的插件运行实例名
    published_plugin_name: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )
    # 拒绝原因(rejected 状态时非空)
    reject_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")

    __table_args__ = (
        UniqueConstraint("name", "version", name="uq_plugin_submission_name_version"),
    )


# ---------------- 外部数据源快照(2026-07-26 多源免费数据持久化) ----------------


class ExternalMarketSnapshot(Base):
    """外部数据源快照(全量持久化,支持历史回溯与 AI 决策上下文)。

    ``ExternalDataPoller`` 周期性从多个免费数据源(CoinGecko / CoinMarketCap /
    Coinglass / FRED / Alpha Vantage / Finnhub)拉取市场数据快照,统一归一化
    后 upsert 到本表,供前端「外部数据源」页面展示 + ``build_context`` 注入
    ``external_data`` 字段供 AI 决策参考。

    设计为「通用多源表」(而非每源一表)理由:
    1. 各源数据结构异构(ticker/macro/funding/fear_greed),但均为「时间序列
       快照」语义,统一存储避免表爆炸;
    2. payload JSONB 容纳源原始结构,前端按 source/data_type 路由渲染;
    3. 查询简单:SELECT * WHERE source=... AND data_type=... AND snapshot_at > ...;
    4. 数据源增减无需迁移(新源只需新 adapter,不复用本表结构)。

    系统级共享(无 tenant_id)—— 公共市场数据。
    """

    __tablename__ = "external_market_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=_gen_uuid
    )
    # 来源标识(coingecko / coinmarketcap / coinglass / fred / alpha_vantage / finnhub)
    source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # 数据类型(ticker / global / fear_greed / funding_rate / macro_indicator / ohlcv / news_sentiment)
    data_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # 关联币种或资产(可空,宏观数据无关联资产;BTC/ETH/.../SP500/DXY 等)
    symbol: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # 关联法币或资产类别(crypto / stock / forex / macro),便于按资产类别筛选
    asset_class: Mapped[str] = mapped_column(
        String(16), nullable=False, default="crypto", index=True
    )
    # 归一化后的关键字段(便于跨源比较;不同 data_type 含义不同):
    # - ticker: price_usd
    # - global: total_market_cap_usd / volume_24h_usd / btc_dominance
    # - fear_greed: value(0-100)
    # - funding_rate: funding_rate_8h_pct
    # - macro_indicator: indicator_value
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 原始完整 payload(JSONB,保留源 API 完整结构供前端展开 / LLM 解读)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    # LLM 可读摘要(可选,由 LLM 异步生成结构化文字版,便于决策注入;
    # 留空表示尚未生成,前端可点击「生成 LLM 摘要」触发)
    llm_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 数据获取状态(success / rate_limited / error / skipped)
    fetch_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="success", index=True
    )
    fetch_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    snapshot_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=False,
        index=True,
    )

    __table_args__ = (
        # 同源同类型同资产同一秒只保留一条(防同秒重复拉取写入)
        # 用 snapshot_at 截到秒;若同秒多次拉取,后写覆盖。
        UniqueConstraint(
            "source", "data_type", "symbol", "snapshot_at",
            name="uq_external_snapshot_src_type_sym_time",
        ),
    )
