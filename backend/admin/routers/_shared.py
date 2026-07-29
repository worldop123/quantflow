"""admin 路由共享层 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 ``admin/routes.py``(3510 行 / 56 端点)过大,按资源域
拆分到 ``admin/routers/`` 目录(12 个子模块)。本模块集中存放跨子模块复用的内容:

- 全部 Pydantic 模型(35 个)
- 跨子模块复用的辅助函数:
  ``_write_admin_audit`` / ``_enum_val`` / ``_require_confirm`` /
  ``_ensure_configs_loaded`` / ``_get_effective_real_trading_system`` /
  ``_build_tenant_read``
- 内存配置全局状态(``_models_config`` / ``_exchanges_config`` / ``_system_config``
  / ``_risk_rules`` / ``_template_overrides``)及其默认值生成函数
  (``_default_models_config`` / ``_default_exchanges_config`` /
  ``_default_system_config`` / ``_default_risk_rules``)——这些默认值函数被
  ``_ensure_configs_loaded`` 调用,必须与本函数同模块
- 通用 import 重新导出(FastAPI / pydantic / sqlalchemy / 业务依赖),子模块
  通过 ``from ._shared import ...`` 显式导入所需名称

注意:``_ensure_configs_loaded`` 使用 ``.update()`` / ``.extend()`` 原地填充
全局状态(而非重新绑定),确保子模块通过 ``from ._shared import _models_config``
获取的引用在惰性初始化后仍指向已被填充的对象。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.audit import build_audit_detail
from common.models import (
    AuditLog,
    Plan,
    Role,
    Subscription,
    Tenant,
    Trader,
    User,
)

logger = logging.getLogger(__name__)


# ---------------- 通用响应模型 ----------------


class PageMeta(BaseModel):
    """分页信封元信息。"""

    total: int
    page: int
    page_size: int


class DashboardResponse(BaseModel):
    """全局看板响应。"""

    total_tenants: int
    active_traders: int
    total_traders: int
    total_users: int
    today_llm_calls: int
    total_trade_volume_usd: float
    alerts_count: int
    system_health: str
    # LLM 调用量近 7 天趋势(日期 -> 调用量)
    llm_trend: list[dict[str, Any]] = Field(default_factory=list)
    # 系统资源使用率(占位,生产可接 node_exporter)
    resource_usage: dict[str, Any] = Field(default_factory=dict)
    # 最近告警列表
    recent_alerts: list[dict[str, Any]] = Field(default_factory=list)


class TenantAdminRead(BaseModel):
    """租户管理视图(含订阅摘要与统计)。"""

    id: str
    name: str
    slug: str
    plan: str
    created_at: str
    # 订阅配额摘要
    max_traders: int = 0
    max_llm_calls_month: int = 0
    max_position_usd: int = 0
    subscription_active: bool = True
    # 统计:用户数 / 交易员数
    user_count: int = 0
    trader_count: int = 0
    # 状态:active / disabled(由订阅 is_active 推导)
    status: str = "active"


class TenantUpdatePayload(BaseModel):
    """编辑租户请求(修改订阅 / 配额 / 状态)。"""

    name: str | None = None
    plan: Plan | None = None
    max_traders: int | None = None
    max_llm_calls_month: int | None = None
    max_position_usd: int | None = None
    subscription_active: bool | None = None


class UserAdminRead(BaseModel):
    """用户管理视图。"""

    id: str
    tenant_id: str
    email: str
    role: str
    is_active: bool
    created_at: str
    # 关联租户名(便于展示)
    tenant_name: str = ""
    language: str = "zh"
    # QF-RTA-1(2026-07-26):用户级真实盘授权标志
    real_trading_authorized: bool = False


class UserUpdatePayload(BaseModel):
    """编辑用户请求(角色 / 状态 / 真实盘授权)。"""

    role: Role | None = None
    is_active: bool | None = None
    # QF-RTA-1(2026-07-26):管理员可开启 / 关闭用户的真实盘下单权限。
    # 仅当系统级开关 settings.real_trading_authorized_system=True 时,本字段 True 才生效。
    real_trading_authorized: bool | None = None


class TraderAdminRead(BaseModel):
    """交易员管理视图(跨租户,含租户名)。"""

    id: str
    name: str
    tenant_id: str
    tenant_name: str = ""
    user_id: str
    exchange: str
    trade_type: str
    symbols: list[str] = Field(default_factory=list)
    strategy_plugin: str
    llm_model: str | None = None
    risk_level: str
    capital_usd: float
    status: str
    created_at: str
    # 累计盈亏(由 positions realized_pnl 汇总,此处简化为 0)
    realized_pnl: float = 0.0


class AuditLogAdminRead(BaseModel):
    """审计日志视图(含用户邮箱 / 租户名便于筛选)。"""

    id: str
    tenant_id: str
    tenant_name: str = ""
    user_id: str | None = None
    user_email: str = ""
    action: str
    resource_type: str | None = None
    resource_id: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
    ip: str | None = None
    created_at: str


class BatchOperatePayload(BaseModel):
    """批量操作请求。"""

    ids: list[str] = Field(min_length=1)
    action: str  # enable / disable / delete / stop
    confirm: bool = False


class BatchOperateResponse(BaseModel):
    """批量操作结果。"""

    entity: str
    action: str
    success_count: int
    failed_count: int
    errors: list[str] = Field(default_factory=list)


class ConfigResponse(BaseModel):
    """通用配置响应(键值对)。"""

    config: dict[str, Any]


class ConfigUpdatePayload(BaseModel):
    """通用配置更新请求。"""

    config: dict[str, Any]


class RiskRuleItem(BaseModel):
    """全局风控规则项。"""

    id: str
    key: str
    label: str
    description: str
    value: Any
    unit: str = ""
    is_active: bool = True


class RiskRuleUpdatePayload(BaseModel):
    """风控规则编辑请求。"""

    label: str | None = None
    description: str | None = None
    value: Any | None = None
    unit: str | None = None
    is_active: bool | None = None


class NotificationTemplateItem(BaseModel):
    """通知模板项。"""

    id: str
    event_type: str
    title_zh: str
    body_zh: str
    title_en: str
    body_en: str


class NotificationTemplateUpdatePayload(BaseModel):
    """通知模板编辑请求。"""

    title_zh: str | None = None
    body_zh: str | None = None
    title_en: str | None = None
    body_en: str | None = None


class RealTradingAuthStatus(BaseModel):
    """真实盘授权状态视图(系统级 + 当前管理员)。"""

    system_authorized: bool
    system_authorized_source: str  # "env" / "runtime_override"
    current_user_authorized: bool  # 当前管理员是否已获真实盘授权
    current_user_email: str
    summary_zh: str  # 中文一句话总结(供前端直接展示)


class RealTradingAuthTogglePayload(BaseModel):
    """系统级真实盘授权切换请求(仅 super_admin)。"""

    system_authorized: bool


class ConfigExportBundle(BaseModel):
    """配置导出包(全量配置快照,敏感字段已脱敏)。"""

    schema_version: str
    exported_at: str  # ISO8601 UTC
    config: dict[str, Any]


class ConfigDiffEntry(BaseModel):
    """单个配置变更项(导出 Diff 中的一条)。"""

    path: str  # 点分路径,如 "models.default_model" / "keys.cn_model.deepseek.api_key"
    section: str  # 顶层分类:models / exchanges / system / telegram / im / risk_rules / keys
    field: str  # 叶子字段名
    before: Any  # 旧值(脱敏)
    after: Any  # 新值(脱敏)
    change_type: str  # added / removed / modified


class ConfigDiffResult(BaseModel):
    """配置 Diff 结果(预览与实际导入均返回)。"""

    added: int
    removed: int
    modified: int
    unchanged: int
    changes: list[ConfigDiffEntry]


class ConfigImportResult(BaseModel):
    """配置导入结果。"""

    applied: bool
    diff: ConfigDiffResult
    skipped_masked: int = 0  # 因提交值为脱敏占位而跳过的字段数
    message: str = ""


class KeyEntryRead(BaseModel):
    """Key 条目响应(脱敏,不含密文)。"""

    category: str
    provider: str
    field_name: str
    masked_value: str
    enabled: bool
    last_tested: str | None = None
    last_updated: str = ""
    test_status: str = "untested"


class KeyCategoryListResponse(BaseModel):
    """分类下 Key 列表响应。"""

    category: str
    items: list[KeyEntryRead]
    total: int


class KeyStoreResponse(BaseModel):
    """全量 Key 响应(按分类组织)。"""

    categories: dict[str, list[KeyEntryRead]]
    total: int
    # 顶部健康度汇总(各分类 enabled/missing/fail/ok 计数)
    summary: dict[str, Any]
    # Key 健康度汇总:{red, yellow, green, by_category: {cat: {red, yellow, green}}}
    health_summary: dict[str, Any] = Field(default_factory=dict)


class KeyUpdatePayload(BaseModel):
    """Key 编辑请求。

    value 为 "***" 或 Fernet 密文时视为未变更(保留已存储值);
    为空串时清空该字段;为新明文时加密落库。
    """

    value: str = "***"
    enabled: bool | None = None


class KeyTestResult(BaseModel):
    """Key 测试结果。"""

    success: bool
    latency_ms: int
    error: str | None = None
    last_tested: str | None = None


class KeyActionResponse(BaseModel):
    """Key 操作结果(启用 / 禁用 / 删除)。"""

    category: str
    provider: str
    field_name: str
    action: str
    success: bool


class KeyHealthReportRead(BaseModel):
    """单条 Key 健康度报告。"""

    category: str
    provider: str
    field: str
    status: str  # red / yellow / green
    reason: str
    suggestion: str


class KeyHealthResponse(BaseModel):
    """Key 健康度报告响应。"""

    reports: list[KeyHealthReportRead]
    summary: dict[str, int]
    by_category: dict[str, dict[str, int]]


class KeyHealthScanResponse(BaseModel):
    """Key 健康度手动扫描结果。"""

    red: int
    yellow: int
    green: int
    alerted_admins: int
    summary: dict[str, int] = Field(default_factory=dict)
    by_category: dict[str, dict[str, int]] = Field(default_factory=dict)


class PlanTemplateCreate(BaseModel):
    """创建套餐模板请求。"""

    code: str = Field(min_length=1, max_length=64, description="套餐唯一代码,如 free/pro/enterprise/team")
    name: str = Field(min_length=1, max_length=128, description="中文名")
    name_en: str = Field(default="", max_length=128, description="英文名")
    description: str = Field(default="", description="套餐描述(功能/限制/适用场景)")
    price_monthly: float = Field(default=0, ge=0, description="月费(USD)")
    max_traders: int = Field(default=1, ge=1, description="交易员配额上限")
    max_llm_calls_month: int = Field(default=100, ge=0, description="月度 LLM 调用配额")
    max_position_usd: int = Field(default=1000, ge=0, description="持仓敞口上限(USD)")
    features: dict[str, Any] = Field(default_factory=dict, description="功能开关 JSONB")
    is_active: bool = Field(default=True, description="是否上架")
    sort_order: int = Field(default=0, description="展示排序(升序)")


class PlanTemplateUpdate(BaseModel):
    """更新套餐模板请求(部分更新)。"""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    name_en: str | None = Field(default=None, max_length=128)
    description: str | None = None
    price_monthly: float | None = Field(default=None, ge=0)
    max_traders: int | None = Field(default=None, ge=1)
    max_llm_calls_month: int | None = Field(default=None, ge=0)
    max_position_usd: int | None = Field(default=None, ge=0)
    features: dict[str, Any] | None = None
    is_active: bool | None = None
    sort_order: int | None = None


class PlanTemplateRead(BaseModel):
    """套餐模板响应。"""

    id: str
    code: str
    name: str
    name_en: str
    description: str
    price_monthly: float
    max_traders: int
    max_llm_calls_month: int
    max_position_usd: int
    features: dict[str, Any]
    is_active: bool
    sort_order: int
    created_at: str = ""
    updated_at: str = ""


class PlanTemplateListResponse(BaseModel):
    """套餐模板列表(分页)。"""

    items: list[PlanTemplateRead]
    total: int
    page: int
    page_size: int


# ---------------- 内存配置存储(系统配置) ----------------
# 说明:模型 / 交易所 / 风控规则 / 通知模板 / 系统参数 的可编辑配置暂存于
# 进程内存,生产环境应替换为 Redis 或专用配置表以支持持久化与多实例共享。
# 当前实现满足后台管理 UI 的即时编辑与展示需求。


def _default_models_config() -> dict[str, Any]:
    """模型配置默认值(从 settings 派生)。"""
    from common.config import settings

    return {
        "default_model": settings.llm_default_model,
        "temperature": settings.llm_temperature,
        "agent_debate_rounds": settings.agent_debate_rounds,
        "deepseek": {
            "api_key_configured": bool(settings.deepseek_api_key),
            "rpm": settings.deepseek_rpm,
            "tpm": settings.deepseek_tpm,
            "cache_enabled": settings.deepseek_cache_enabled,
        },
        "free_models": {
            "agnes": {
                "enabled": bool(settings.agnes_base_url),
                "model": settings.agnes_model,
                "rpm": settings.agnes_rpm,
            },
            "mimo": {
                "enabled": bool(settings.mimo_api_key),
                "model": settings.mimo_model,
                "rpm": settings.mimo_rpm,
            },
            "siliconflow": {
                "enabled": bool(settings.siliconflow_api_key),
                "model": settings.siliconflow_model,
                "rpm": settings.siliconflow_rpm,
            },
            "kimi": {
                "enabled": bool(settings.kimi_api_key),
                "model": settings.kimi_model,
                "rpm": settings.kimi_rpm,
            },
        },
        # Solo-016 S-7:数据整理模型(agnes 默认,admin 可配,不对普通用户暴露)
        "data_preparation": {
            "enabled": settings.data_preparation_enabled,
            "provider": settings.data_preparation_provider,
            "model": settings.data_preparation_model,
        },
        "semantic_cache": {
            "enabled": settings.semantic_cache_enabled,
            "ttl_sec": settings.semantic_cache_ttl_sec,
        },
    }


def _default_exchanges_config() -> dict[str, Any]:
    """交易所配置默认值。"""
    return {
        "supported": ["binance", "okx", "bybit", "gate", "bitget", "deribit"],
        "testnet_supported": ["binance", "okx", "bybit", "gate"],
        "default_exchange": "binance",
        "connection_timeout_sec": 10,
        "rate_limit_enabled": True,
    }


def _default_system_config() -> dict[str, Any]:
    """系统参数默认值(从 settings 派生)。"""
    from common.config import settings

    return {
        "app_env": settings.app_env,
        "app_debug": settings.app_debug,
        "rate_limit_max_requests": settings.rate_limit_max_requests,
        "rate_limit_window_seconds": settings.rate_limit_window_seconds,
        "market_data_bus": settings.market_data_bus,
        "market_data_stale_threshold_sec": settings.market_data_stale_threshold_sec,
        "access_token_expire_minutes": settings.access_token_expire_minutes,
        # QF-P2-5(solo-018):登录图形/算术验证码开关(默认开启,可后台关闭)
        "captcha_enabled": settings.captcha_enabled,
        "captcha_type": settings.captcha_type,
        "captcha_length": settings.captcha_length,
        "captcha_ttl_sec": settings.captcha_ttl_sec,
        # QF-P2-5b(solo-018):注册邮箱验证码开关(默认开启,可后台关闭)
        "register_email_verification_enabled": getattr(
            settings, "register_email_verification_enabled", True
        ),
        # 登录图形验证码开关别名(与 captcha_enabled 同值,用于 UI 展示语义化)
        "login_captcha_enabled": settings.captcha_enabled,
    }


def _default_risk_rules() -> list[dict[str, Any]]:
    """全局风控规则默认值。"""
    return [
        {
            "id": "max_exposure",
            "key": "max_exposure",
            "label": "最大敞口",
            "description": "全账户总名义敞口上限(USD),超出则禁止新开仓",
            "value": 100000,
            "unit": "USD",
            "is_active": True,
        },
        {
            "id": "max_single_loss",
            "key": "max_single_loss",
            "label": "单仓亏损上限",
            "description": "单笔持仓最大允许亏损(USD),触及自动平仓",
            "value": 5000,
            "unit": "USD",
            "is_active": True,
        },
        {
            "id": "max_drawdown",
            "key": "max_drawdown",
            "label": "总回撤上限",
            "description": "账户相对净值的最大回撤百分比,触及触发熔断",
            "value": 20,
            "unit": "%",
            "is_active": True,
        },
        {
            "id": "max_leverage",
            "key": "max_leverage",
            "label": "杠杆上限",
            "description": "单仓允许的最大杠杆倍数",
            "value": 10,
            "unit": "x",
            "is_active": True,
        },
        {
            "id": "circuit_breaker_cooldown",
            "key": "circuit_breaker_cooldown",
            "label": "熔断冷却时间",
            "description": "熔断触发后的冷却时长(秒),期间禁止开新仓",
            "value": 300,
            "unit": "s",
            "is_active": True,
        },
    ]


# 进程内可编辑配置(初始化为默认值的深拷贝,PUT 时覆盖)
_models_config: dict[str, Any] = {}
_exchanges_config: dict[str, Any] = {}
_system_config: dict[str, Any] = {}
_risk_rules: list[dict[str, Any]] = []
# 通知模板覆盖(以 event_type 为键,值为 {zh: {...}, en: {...}} 部分覆盖)
_template_overrides: dict[str, dict[str, dict[str, str]]] = {}


def _ensure_configs_loaded() -> None:
    """惰性初始化内存配置(首次访问时填充默认值)。

    注意:使用 ``.update()`` / ``.extend()`` 原地填充而非重新绑定,确保子模块
    通过 ``from ._shared import _models_config`` 获取的引用在初始化后仍指向
    已被填充的对象(拆分自单文件 ``admin/routes.py`` 时,原 ``=`` 重新绑定
    语义改为原地填充以适配多模块共享同一可变对象)。
    """
    global _models_config, _exchanges_config, _system_config, _risk_rules
    if not _models_config:
        _models_config.update(_default_models_config())
    if not _exchanges_config:
        _exchanges_config.update(_default_exchanges_config())
    if not _system_config:
        _system_config.update(_default_system_config())
    if not _risk_rules:
        _risk_rules.extend(_default_risk_rules())


# ---------------- Redis 持久化(solo-018 S-0b-1:修复重启后配置丢失) ----------------

_CONFIG_REDIS_KEY_PREFIX = "admin:config:"
_CONFIG_REDIS_KEYS = {
    "models": _CONFIG_REDIS_KEY_PREFIX + "models",
    "exchanges": _CONFIG_REDIS_KEY_PREFIX + "exchanges",
    "system": _CONFIG_REDIS_KEY_PREFIX + "system",
    "risk_rules": _CONFIG_REDIS_KEY_PREFIX + "risk_rules",
    "telegram": _CONFIG_REDIS_KEY_PREFIX + "telegram",
    "im": _CONFIG_REDIS_KEY_PREFIX + "im",
    "template_overrides": _CONFIG_REDIS_KEY_PREFIX + "template_overrides",
}
_config_save_scheduled: bool = False


async def _config_load_from_redis() -> None:
    """启动时从 Redis 加载所有持久化配置(覆盖默认值)。

    Redis 不可用或无数据时静默保留默认值(KeyStore 同款降级策略)。
    """
    global _models_config, _exchanges_config, _system_config, _risk_rules
    global _template_overrides
    try:
        from common.redis_client import get_redis

        redis = get_redis()
        if redis is None:
            return
        # models
        raw = await redis.get(_CONFIG_REDIS_KEYS["models"])
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    _models_config.clear()
                    _models_config.update(data)
            except Exception as exc:  # noqa: BLE001 - 2026-07-26 CLEAN-16:此前 except:pass 静默吞 JSON 解析错,Redis 存了脏数据(部分写/crash)时 admin 改了配置不生效且无任何告警
                logger.warning("[CONFIG] Redis 加载 models 失败(降级默认值): %s raw[:80]=%r", exc, raw[:80])
        # exchanges
        raw = await redis.get(_CONFIG_REDIS_KEYS["exchanges"])
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    _exchanges_config.clear()
                    _exchanges_config.update(data)
            except Exception as exc:  # noqa: BLE001 - 2026-07-26 CLEAN-16
                logger.warning("[CONFIG] Redis 加载 exchanges 失败(降级默认值): %s raw[:80]=%r", exc, raw[:80])
        # system
        raw = await redis.get(_CONFIG_REDIS_KEYS["system"])
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    _system_config.clear()
                    _system_config.update(_default_system_config())
                    _system_config.update(data)
                    # 同步 captcha 开关到 settings(进程级热生效)
                    _sync_captcha_to_settings_from_config(_system_config)
                    _sync_register_email_to_settings(_system_config)
            except Exception as exc:  # noqa: BLE001 - 2026-07-26 CLEAN-16
                logger.warning("[CONFIG] Redis 加载 system 失败(降级默认值): %s raw[:80]=%r", exc, raw[:80])
        # risk_rules
        raw = await redis.get(_CONFIG_REDIS_KEYS["risk_rules"])
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, list):
                    _risk_rules.clear()
                    _risk_rules.extend(data)
            except Exception as exc:  # noqa: BLE001 - 2026-07-26 CLEAN-16
                logger.warning("[CONFIG] Redis 加载 risk_rules 失败(降级默认值): %s raw[:80]=%r", exc, raw[:80])
        # template_overrides
        raw = await redis.get(_CONFIG_REDIS_KEYS["template_overrides"])
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    _template_overrides.clear()
                    _template_overrides.update(data)
            except Exception as exc:  # noqa: BLE001 - 2026-07-26 CLEAN-16
                logger.warning("[CONFIG] Redis 加载 template_overrides 失败(降级默认值): %s raw[:80]=%r", exc, raw[:80])
        logger.info(
            "[CONFIG] 从 Redis 加载 admin 配置(models=%d, exchanges=%d, system=%d, risk=%d)",
            len(_models_config), len(_exchanges_config),
            len(_system_config), len(_risk_rules),
        )
    except Exception as exc:
        logger.warning("[CONFIG] 从 Redis 加载配置失败(降级默认值): %s", exc)


def _schedule_config_save(names: set[str] | None = None) -> None:
    """异步触发 Redis 保存(fire-and-forget,不阻塞请求)。

    Args:
        names: 要保存的配置名集合(None = 保存全部),支持
               models/exchanges/system/risk_rules/telegram/im/template_overrides。
    """
    global _config_save_scheduled

    async def _do_save() -> None:
        global _config_save_scheduled
        try:
            from common.redis_client import get_redis
            redis = get_redis()
            if redis is None:
                return
            targets = names if names else set(_CONFIG_REDIS_KEYS.keys())
            pipe = redis.pipeline()
            payloads: dict[str, Any] = {
                "models": _models_config,
                "exchanges": _exchanges_config,
                "system": _system_config,
                "risk_rules": _risk_rules,
                "template_overrides": _template_overrides,
            }
            for name in targets:
                if name not in payloads:
                    continue
                key = _CONFIG_REDIS_KEYS[name]
                pipe.set(key, json.dumps(payloads[name], ensure_ascii=False, default=str))
            await pipe.execute()
        except Exception as exc:
            logger.warning("[CONFIG] 保存 admin 配置到 Redis 失败(降级内存): %s", exc)
        finally:
            _config_save_scheduled = False

    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            _config_save_scheduled = True
            loop.create_task(_do_save())
    except RuntimeError:
        pass


def _sync_captcha_to_settings_from_config(cfg: dict[str, Any]) -> None:
    """从 system_config 同步 captcha 字段到 settings(启动时从 Redis 加载后调用)。"""
    from common.config import settings
    if "captcha_enabled" in cfg and isinstance(cfg["captcha_enabled"], bool):
        settings.captcha_enabled = cfg["captcha_enabled"]
    if "captcha_type" in cfg and isinstance(cfg["captcha_type"], str):
        if cfg["captcha_type"] in ("arithmetic", "image"):
            settings.captcha_type = cfg["captcha_type"]
    if "captcha_length" in cfg and isinstance(cfg["captcha_length"], int):
        settings.captcha_length = max(3, min(8, cfg["captcha_length"]))
    if "captcha_ttl_sec" in cfg and isinstance(cfg["captcha_ttl_sec"], int):
        settings.captcha_ttl_sec = max(60, min(3600, cfg["captcha_ttl_sec"]))


def _sync_register_email_to_settings(cfg: dict[str, Any]) -> None:
    """同步注册邮箱验证码开关到 settings。"""
    from common.config import settings
    val = cfg.get("register_email_verification_enabled", True)
    settings.register_email_verification_enabled = bool(val)


# ---------------- 辅助:审计日志写入 ----------------


async def _write_admin_audit(
    session: AsyncSession,
    *,
    admin_user: User,
    action: str,
    resource_type: str | None = None,
    resource_id: str | None = None,
    detail: dict[str, Any] | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    request: Request | None = None,
) -> None:
    """记录后台管理操作审计日志(归属管理员所在租户)。

    Phase 4.5 增强:支持 ``before`` / ``after`` 快照。当提供时,detail 会合并
    ``{before, after, summary}`` 结构(由 ``build_audit_detail`` 构造),便于审计
    查看器渲染 diff;未提供时保持向后兼容(仅写 ``detail``)。

    Args:
        before: 变更前快照(整体配置 / 资源状态)。
        after: 变更后快照。
        detail: 额外字段(如 ``{"keys": [...]}``、``{"reason": "..."}``),
            会与 before/after 快照合并。
    """
    ip = None
    if request is not None and request.client is not None:
        ip = request.client.host
    final_detail = build_audit_detail(before=before, after=after, extra=detail)
    # ASO-4.5:注入 trace_id(由 main.py trace_id_middleware 注入到 request.state),
    # 便于跨日志/审计/告警串联同一请求链路。与 audit_decorator 保持一致。
    if request is not None:
        trace_id = getattr(request.state, "trace_id", None)
        if trace_id:
            final_detail = {**final_detail, "trace_id": trace_id}
    session.add(
        AuditLog(
            tenant_id=admin_user.tenant_id,
            user_id=admin_user.id,
            action=f"admin.{action}",
            resource_type=resource_type,
            resource_id=resource_id,
            detail=final_detail,
            ip=ip,
        )
    )


def _enum_val(v: Any) -> str:
    """枚举 -> 字符串值(非枚举原样返回)。"""
    return v.value if hasattr(v, "value") else str(v)


def _require_confirm(confirm: bool, operation: str) -> None:
    """危险操作二次确认校验。"""
    if not confirm:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"危险操作 {operation} 需要二次确认:请添加 ?confirm=true 参数",
        )


# ---------------- 辅助:真实盘授权系统开关(QF-RTA-1) ----------------


# 运行时覆盖层委托给 common/config.py 的模块级函数,确保 ExecutionOrchestrator
# 与 admin API 共用同一来源(避免两边各持一份状态导致不一致)。
# 详见 common/config.py:set_real_trading_system_runtime_override / get_effective_real_trading_system。


def _get_effective_real_trading_system() -> tuple[bool, str]:
    """返回当前生效的系统级真实盘授权开关及来源(委托 config.py 模块级函数)。"""
    from common.config import get_effective_real_trading_system

    return get_effective_real_trading_system()


# ---------------- 辅助:租户视图构建 ----------------


async def _build_tenant_read(
    session: AsyncSession, tenant: Tenant
) -> TenantAdminRead:
    """构建租户管理视图(含订阅摘要与统计)。"""
    # 订阅摘要(取最新一条 active 订阅)
    sub_row = await session.execute(
        select(Subscription)
        .where(Subscription.tenant_id == tenant.id)
        .order_by(Subscription.period_end.desc())
        .limit(1)
    )
    sub = sub_row.scalar_one_or_none()
    user_count = (
        await session.scalar(
            select(func.count(User.id)).where(User.tenant_id == tenant.id)
        )
        or 0
    )
    trader_count = (
        await session.scalar(
            select(func.count(Trader.id)).where(Trader.tenant_id == tenant.id)
        )
        or 0
    )
    return TenantAdminRead(
        id=str(tenant.id),
        name=tenant.name,
        slug=tenant.slug,
        plan=_enum_val(tenant.plan),
        created_at=tenant.created_at.isoformat() if tenant.created_at else "",
        max_traders=sub.max_traders if sub else 0,
        max_llm_calls_month=sub.max_llm_calls_month if sub else 0,
        max_position_usd=sub.max_position_usd if sub else 0,
        subscription_active=sub.is_active if sub else True,
        user_count=user_count,
        trader_count=trader_count,
        status="active" if (sub is None or sub.is_active) else "disabled",
    )
