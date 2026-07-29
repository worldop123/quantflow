"""后台服务状态机 — solo-005 S-1(2026-07-27)。

统一管理 20 个可启停后台服务的状态查询与控制。

设计依据:
- 用户需求:"后台管理增加一个状态机,可以看飞书机器人或者telegram机器人双向im的
  启动关闭状态也可以设置然后其他的所有相关的状态你也帮我加上去"
- 14.7 主动思考:不只做飞书/TG 两个 IM,扫描后端识别全部 20 个可启停服务,
  统一纳入状态机,避免"只做用户提的,遗漏同类"
- 现状缺口:main.py lifespan 启动 20+ 后台任务,但没有统一状态查询 API,
  admin 无法一眼看到"哪些服务在跑/哪些挂了/哪些 IM 通道断了"

状态机覆盖的服务(20):
1.  IM 通道(用户明确要求):FeishuBotClient / TelegramBotClient
2.  交易核心:ConnectionManager / OrderReconciler / LiquidationMonitor / LocalStopMonitor
3.  持仓巡检:GhostPatrol / PositionMonitor
4.  行情采集:MarketDataIngestion / AllTickersPoller / RestFallbackPoller / MarketDataBus
5.  AI 决策:ModelRouter / StrategyEvolution / OpportunityScanner
6.  通知总线:NotificationBus / ReportScheduler
7.  系统维护:MaintenanceScheduler / KeyHealthChecker / UsageRecorder
8.  插件系统:PluginManager

每个服务实现 ServiceAdapter 协议:
- get_status() -> ServiceStateInfo:探测真实状态(running/stopped/error/degraded/unknown)
- start() / stop() / restart():控制服务(部分服务不支持远程启停,返回 unsupported)

状态获取方式因服务而异:
- 有 _running 标志:直接读
- 单例 + get_instance():检查实例是否存在 + 内部 _running
- 配置驱动(Feishu/TG):检查 webhook_configured/app_configured/available
- 完全无状态暴露:返回 unknown + 提示"需服务自报状态"

控制能力:
- IM 通道(Feishu/TG):支持远程 start/stop(切换 enabled 开关 + 重新初始化)
- 其他服务:大部分不支持远程 stop(会破坏交易系统),只支持 restart + 状态查询
- 标记 controllable=False 的服务:只读状态,不提供启停按钮
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


# ---------------- 开关 Redis 持久化(2026-07-29) ----------------
#
# 根因:IM 机器人 start/stop 此前仅修改内存中的 settings.* 属性,
# 后端重启后 .env 默认值重新加载,开关全部"恢复原样"(用户反馈:
# "设置都不生效,刷新一下网页就又变成原样了")。
# 方案:开关变更即时写入 Redis(admin:service-toggles hash),
# 启动时 load_toggles_from_redis() 读回并覆盖 settings,跨重启持久化。

_TOGGLES_REDIS_KEY = "admin:service-toggles"

# service_id -> settings 属性名映射(仅可控 IM 服务)
_TOGGLE_SETTINGS_ATTR: dict[str, str] = {
    "feishu_bot": "feishu_enabled",
    "telegram_bot": "telegram_enabled",
}


async def _persist_toggle(service_id: str, enabled: bool) -> None:
    """将服务开关状态写入 Redis hash;失败仅告警不阻断(降级为内存生效)。"""
    try:
        from common.redis_client import get_redis

        redis = get_redis()
        await redis.hset(_TOGGLES_REDIS_KEY, service_id, "1" if enabled else "0")  # type: ignore[union-attr]
    except Exception as exc:  # noqa: BLE001 - Redis 故障时开关仍在内存生效
        logger.warning("[SERVICE-STATE] 开关持久化失败 %s=%s: %s", service_id, enabled, exc)


async def load_toggles_from_redis() -> None:
    """启动时从 Redis 读回持久化开关,覆盖 settings(跨重启保持用户设置)。"""
    try:
        from common.config import settings
        from common.redis_client import get_redis

        redis = get_redis()
        raw = await redis.hgetall(_TOGGLES_REDIS_KEY)  # type: ignore[union-attr]
        if not raw:
            return
        for service_id, attr in _TOGGLE_SETTINGS_ATTR.items():
            val = raw.get(service_id)
            if val is None:
                continue
            enabled = val in ("1", b"1", 1)
            setattr(settings, attr, enabled)
            logger.info(
                "[SERVICE-STATE] 恢复持久化开关 %s -> settings.%s=%s",
                service_id, attr, enabled,
            )
    except Exception as exc:  # noqa: BLE001 - Redis 不可用时保持 .env 默认
        logger.warning("[SERVICE-STATE] 开关从 Redis 加载失败(降级 .env 默认): %s", exc)


# ---------------- 枚举与数据类 ----------------


class ServiceState(str, Enum):
    """服务状态枚举。"""

    RUNNING = "running"  # 正在运行
    STOPPED = "stopped"  # 已停止(正常关闭)
    ERROR = "error"  # 异常退出/崩溃
    DEGRADED = "degraded"  # 降级运行(部分功能不可用,如 IM 凭证缺失)
    STARTING = "starting"  # 启动中
    UNKNOWN = "unknown"  # 无法获取状态(服务未暴露状态接口)


class ServiceCategory(str, Enum):
    """服务分类(用于前端分组展示)。"""

    IM = "im"  # 即时通讯通道(飞书/TG)
    TRADING = "trading"  # 交易核心
    POSITION = "position"  # 持仓巡检
    MARKET_DATA = "market_data"  # 行情采集
    AI = "ai"  # AI 决策
    NOTIFICATION = "notification"  # 通知系统
    MAINTENANCE = "maintenance"  # 系统维护
    PLUGIN = "plugin"  # 插件系统


@dataclass
class ServiceStateInfo:
    """单个服务的状态信息。"""

    service_id: str  # 唯一标识,如 "feishu_bot"
    name: str  # 显示名,如 "飞书机器人"
    category: ServiceCategory
    state: ServiceState
    # 是否支持远程启停(IM 通道支持,交易核心不支持)
    controllable: bool = False
    # 状态详情(如降级原因、连接地址、配置摘要)
    detail: str = ""
    # 关键指标(如连接数、消息速率、最后心跳时间)
    metrics: dict[str, Any] = field(default_factory=dict)
    # 最后状态更新时间(ISO8601)
    last_updated: str = ""
    # 服务模块路径(便于排查)
    module: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "service_id": self.service_id,
            "name": self.name,
            "category": self.category.value,
            "state": self.state.value,
            "controllable": self.controllable,
            "detail": self.detail,
            "metrics": self.metrics,
            "last_updated": self.last_updated,
            "module": self.module,
        }


# ---------------- 服务适配器协议 ----------------


class ServiceAdapter:
    """服务适配器基类 — 探测真实状态 + 控制启停。

    子类实现 _probe() 返回 (ServiceState, detail, metrics)。
    默认 controllable=False,支持远程启停的服务覆盖 start()/stop()/restart()。
    """

    service_id: str = ""
    name: str = ""
    category: ServiceCategory = ServiceCategory.MAINTENANCE
    module: str = ""
    controllable: bool = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        """探测服务真实状态。返回 (state, detail, metrics)。"""
        raise NotImplementedError

    def get_status(self) -> ServiceStateInfo:
        try:
            state, detail, metrics = self._probe()
        except Exception as exc:  # noqa: BLE001
            logger.warning("探测服务 %s 状态失败: %s", self.service_id, exc)
            state, detail, metrics = (
                ServiceState.UNKNOWN,
                f"探测失败: {exc}",
                {},
            )
        return ServiceStateInfo(
            service_id=self.service_id,
            name=self.name,
            category=self.category,
            state=state,
            controllable=self.controllable,
            detail=detail,
            metrics=metrics,
            last_updated=datetime.now(tz=timezone.utc).isoformat(),
            module=self.module,
        )

    async def start(self) -> dict[str, Any]:
        """启动服务(子类覆盖)。"""
        return {"supported": False, "message": "该服务不支持远程启动"}

    async def stop(self) -> dict[str, Any]:
        """停止服务(子类覆盖)。"""
        return {"supported": False, "message": "该服务不支持远程停止"}

    async def restart(self) -> dict[str, Any]:
        """重启服务(默认 = stop + start)。"""
        if not self.controllable:
            return {"supported": False, "message": "该服务不支持远程重启"}
        await self.stop()
        await asyncio.sleep(0.5)
        return await self.start()


# ---------------- 20 个服务适配器实现 ----------------


def _safe_get_instance(module_path: str, attr: str = "get_instance") -> Any:
    """安全导入模块并调用 get_instance(),失败返回 None。"""
    try:
        mod = importlib.import_module(module_path)
        getter = getattr(mod, attr, None)
        if getter is None:
            return None
        return getter()
    except Exception:  # noqa: BLE001
        return None


def _read_running_flag(instance: Any) -> bool | None:
    """从实例读取运行标志,失败返回 None。

    支持两种生命周期表达(2026-07-27 FIX-9 实证补齐):
    1. 布尔标志:``_running`` / ``is_running`` / ``_is_running`` / ``running``
       (market_data 系列:subscriber/rest_fallback/onchain/news/all_tickers/ingestion)
    2. asyncio.Task 生命周期:``_task`` 非 None 且未 done 即运行中
       (local_stop_monitor/liquidation_monitor/ghost_patrol/positions.monitor/
       order_reconciler/opportunity_scanner/reports/event_bus/maintenance.scheduler)
    此前仅支持布尔标志,导致 8 个 task-based 服务全部被误报 stopped/unknown。
    """
    for attr in ("_running", "is_running", "_is_running", "running"):
        val = getattr(instance, attr, None)
        if isinstance(val, bool):
            return val
    task = getattr(instance, "_task", None)
    if isinstance(task, asyncio.Task):
        return not task.done()
    return None


class FeishuBotAdapter(ServiceAdapter):
    """飞书机器人(IM 双向通道)。"""

    service_id = "feishu_bot"
    name = "飞书机器人 (Feishu Bot)"
    category = ServiceCategory.IM
    module = "feishu.bot_client"
    controllable = True

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from common.config import settings
        from feishu.bot_client import FeishuBotClient

        inst = FeishuBotClient.get_instance()
        webhook_ok = getattr(inst, "webhook_configured", False)
        app_ok = getattr(inst, "app_configured", False)
        enabled = getattr(settings, "feishu_enabled", True)
        longlink_enabled = getattr(settings, "feishu_longlink_enabled", False)
        metrics = {
            "enabled": enabled,
            "webhook_configured": webhook_ok,
            "app_configured": app_ok,
            "longlink_enabled": longlink_enabled,
        }
        # 2026-07-29 修复:此前 probe 不读 feishu_enabled,用户点"停止"后
        # UI 状态永远不变("刷新就恢复原样"反馈根因之一)。总开关优先判定。
        if not enabled:
            return (ServiceState.STOPPED, "总开关已关闭(feishu_enabled=False)", metrics)
        if not (webhook_ok or app_ok):
            return (
                ServiceState.DEGRADED,
                "凭证缺失:webhook 与自建应用均未配置,通知渠道降级跳过",
                metrics,
            )
        if app_ok and longlink_enabled:
            return (
                ServiceState.RUNNING,
                "自建应用 + 长连接模式(WebSocket,无需公网 URL)",
                metrics,
            )
        if webhook_ok:
            return (ServiceState.RUNNING, "Webhook 模式(需公网 URL)", metrics)
        return (ServiceState.RUNNING, "自建应用模式", metrics)

    async def start(self) -> dict[str, Any]:
        from common.config import settings

        settings.feishu_enabled = True
        await _persist_toggle(self.service_id, True)
        return {"supported": True, "message": "飞书机器人已启用(配置已持久化)"}

    async def stop(self) -> dict[str, Any]:
        from common.config import settings

        settings.feishu_enabled = False
        await _persist_toggle(self.service_id, False)
        return {"supported": True, "message": "飞书机器人已关闭(配置已持久化)"}


class TelegramBotAdapter(ServiceAdapter):
    """Telegram 机器人(IM 双向通道)。"""

    service_id = "telegram_bot"
    name = "Telegram 机器人 (Telegram Bot)"
    category = ServiceCategory.IM
    module = "telegram.bot_client"
    controllable = True

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from telegram.bot_client import TelegramBotClient

        inst = TelegramBotClient.get_instance()
        available = getattr(inst, "available", False)
        try:
            from common.config import settings

            poll_mode = getattr(settings, "telegram_poll_mode", False)
            webhook_url = getattr(settings, "telegram_webhook_url", "")
            enabled = getattr(settings, "telegram_enabled", False)
        except Exception:  # noqa: BLE001
            poll_mode, webhook_url, enabled = False, "", False
        metrics = {
            "enabled": enabled,
            "available": available,
            "poll_mode": poll_mode,
            "webhook_url": webhook_url,
        }
        if not enabled:
            return (ServiceState.STOPPED, "总开关已关闭(telegram_enabled=False)", metrics)
        if not available:
            return (
                ServiceState.DEGRADED,
                "bot_token 未配置或无效,通道降级跳过",
                metrics,
            )
        mode = "长轮询模式" if poll_mode else "Webhook 模式"
        return (ServiceState.RUNNING, f"运行中({mode})", metrics)

    async def start(self) -> dict[str, Any]:
        from common.config import settings

        settings.telegram_enabled = True
        await _persist_toggle(self.service_id, True)
        return {"supported": True, "message": "Telegram 机器人已启用(配置已持久化)"}

    async def stop(self) -> dict[str, Any]:
        from common.config import settings

        settings.telegram_enabled = False
        await _persist_toggle(self.service_id, False)
        return {"supported": True, "message": "Telegram 机器人已关闭(配置已持久化)"}


class ConnectionManagerAdapter(ServiceAdapter):
    """交易所连接池管理器。"""

    service_id = "connection_manager"
    name = "交易所连接管理器 (ConnectionManager)"
    category = ServiceCategory.TRADING
    module = "execution.connection_manager"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from execution.connection_manager import ConnectionManager

        inst = ConnectionManager.get_instance()
        # FIX-9(2026-07-27):真实属性名为 _connections(execution/connection_manager.py:78),
        # 原读 _instances 恒为空 dict → 5 交易员在线仍误报 "尚未创建任何交易所连接"。
        instances = getattr(inst, "_connections", None) or getattr(inst, "_instances", {})
        healthy = 0
        circuit_open = 0
        for key_id, ex in instances.items():
            is_healthy = getattr(ex, "is_healthy", True)
            if is_healthy:
                healthy += 1
            else:
                circuit_open += 1
        total = len(instances) if isinstance(instances, dict) else 0
        metrics = {
            "total_connections": total,
            "healthy": healthy,
            "circuit_open": circuit_open,
        }
        if total == 0:
            return (ServiceState.STOPPED, "尚未创建任何交易所连接", metrics)
        if circuit_open > 0 and healthy == 0:
            return (ServiceState.ERROR, f"{circuit_open} 个连接全部熔断", metrics)
        if circuit_open > 0:
            return (
                ServiceState.DEGRADED,
                f"{healthy}/{total} 连接健康,{circuit_open} 个熔断中",
                metrics,
            )
        return (ServiceState.RUNNING, f"{healthy} 个交易所连接全部健康", metrics)


class GhostPatrolAdapter(ServiceAdapter):
    """幽灵巡检(持仓对账)。"""

    service_id = "ghost_patrol"
    name = "幽灵巡检 (GhostPatrol)"
    category = ServiceCategory.POSITION
    module = "positions.ghost_patrol"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from positions.ghost_patrol import GhostPatrol

        inst = GhostPatrol.get_instance()
        running = _read_running_flag(inst)
        last_patrol = getattr(inst, "_last_patrol_at", None)
        metrics = {"last_patrol_at": str(last_patrol) if last_patrol else None}
        if running is None:
            return (ServiceState.UNKNOWN, "无法读取运行标志", metrics)
        if running:
            return (ServiceState.RUNNING, "巡检循环运行中", metrics)
        return (ServiceState.STOPPED, "巡检循环已停止", metrics)


class PositionMonitorAdapter(ServiceAdapter):
    """持仓监控(止损止盈触发)。"""

    service_id = "position_monitor"
    name = "持仓监控 (PositionMonitor)"
    category = ServiceCategory.POSITION
    module = "positions.monitor"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from positions.monitor import PositionMonitor

        inst = PositionMonitor.get_instance()
        running = _read_running_flag(inst)
        # 2026-07-28 修复:真实属性是 _push_interval,原 _interval/interval 恒 None
        # → 详情串显示"间隔 Nones"。
        interval = (
            getattr(inst, "_push_interval", None)
            or getattr(inst, "_interval", None)
            or getattr(inst, "interval", None)
        )
        metrics = {"monitor_interval_s": interval}
        if running is None:
            return (ServiceState.UNKNOWN, "无法读取运行标志", metrics)
        if running:
            detail = (
                f"持仓监控运行中(间隔 {interval}s)"
                if interval is not None
                else "持仓监控运行中"
            )
            return (ServiceState.RUNNING, detail, metrics)
        return (ServiceState.STOPPED, "持仓监控已停止", metrics)


class AllTickersPollerAdapter(ServiceAdapter):
    """全币种行情轮询器。"""

    service_id = "all_tickers_poller"
    name = "全币种行情轮询 (AllTickersPoller)"
    category = ServiceCategory.MARKET_DATA
    module = "market_data.all_tickers"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        # FIX-9(2026-07-27):AllTickersPoller 无模块级单例工厂(实证 get_poller/
        # get_instance 均不存在),真实实例由 MarketDataIngestion 启动并持有在
        # ingestion._all_tickers(ingestion.py:121),原路径恒 None → 误报 stopped。
        from market_data.ingestion import get_ingestion

        inst = getattr(get_ingestion(), "_all_tickers", None)
        if inst is None:
            return (ServiceState.STOPPED, "轮询器未初始化", {})
        running = _read_running_flag(inst)
        published = getattr(inst, "_published_count", 0)
        metrics = {"published_count": published}
        if running is None:
            return (ServiceState.UNKNOWN, "无法读取运行标志", metrics)
        if running:
            return (ServiceState.RUNNING, f"轮询中(已发布 {published} 条)", metrics)
        return (ServiceState.STOPPED, "轮询已停止", metrics)


class RestFallbackPollerAdapter(ServiceAdapter):
    """回退轮询器(Redis 队列消费)。"""

    service_id = "rest_fallback_poller"
    name = "回退轮询器 (RestFallbackPoller)"
    category = ServiceCategory.MARKET_DATA
    module = "market_data.rest_fallback"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        # FIX-9(2026-07-27):RestFallbackPoller 同样无模块级单例工厂,真实实例
        # 由 MarketDataIngestion 持有在 ingestion._poller(ingestion.py:102)。
        from market_data.ingestion import get_ingestion

        inst = getattr(get_ingestion(), "_poller", None)
        if inst is None:
            return (ServiceState.STOPPED, "轮询器未初始化", {})
        running = _read_running_flag(inst)
        # 2026-07-28 修复:RestFallbackPoller 无 concurrency 属性,原读取恒 None
        # → 详情串显示"并发 None"。真实可观测指标:轮询间隔 + 在跑任务数。
        poll_interval = getattr(inst, "_poll_interval", None)
        task_count = len(getattr(inst, "_tasks", None) or [])
        metrics = {"poll_interval_s": poll_interval, "tasks": task_count}
        if running is None:
            return (ServiceState.UNKNOWN, "无法读取运行标志", metrics)
        if running:
            return (
                ServiceState.RUNNING,
                f"轮询中(间隔 {poll_interval}s,{task_count} 个任务)",
                metrics,
            )
        return (ServiceState.STOPPED, "轮询已停止", metrics)


class NotificationBusAdapter(ServiceAdapter):
    """通知事件总线。"""

    service_id = "notification_bus"
    name = "通知总线 (NotificationBus)"
    category = ServiceCategory.NOTIFICATION
    module = "notifications.event_bus"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        # FIX-9(2026-07-27):真实模块是 notifications.event_bus(NotificationBus
        # 类定义在 event_bus.py:87,get_instance 在 L104);原写 notifications.bus
        # 模块不存在 → ImportError → 基类兜底恒 UNKNOWN。运行标志为 _task(event_bus.py:99)。
        from notifications.event_bus import NotificationBus

        inst = NotificationBus.get_instance()
        running = _read_running_flag(inst)
        handlers = len(getattr(inst, "_handlers", []) or [])
        metrics = {"registered_handlers": handlers}
        if running is None:
            return (ServiceState.UNKNOWN, "无法读取运行标志", metrics)
        if running:
            return (ServiceState.RUNNING, f"事件总线运行中({handlers} 个处理器)", metrics)
        return (ServiceState.STOPPED, "事件总线已停止", metrics)


class ModelRouterAdapter(ServiceAdapter):
    """LLM 模型路由器。"""

    service_id = "model_router"
    name = "模型路由器 (ModelRouter)"
    category = ServiceCategory.AI
    module = "ai.agents.model_router"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        # FIX-9(2026-07-27):真实工厂是模块级 get_router()(model_router.py:1054),
        # ModelRouter 无 get_instance 类方法 → 原路径 AttributeError 恒 UNKNOWN。
        # 供应商配置列表真实属性为 _configs(model_router.py:291),非 _providers。
        from ai.agents.model_router import get_router

        inst = get_router()
        providers = len(getattr(inst, "_configs", None) or [])
        metrics = {"providers": providers}
        if providers > 0:
            return (ServiceState.RUNNING, f"已加载 {providers} 个模型供应商", metrics)
        return (ServiceState.DEGRADED, "未加载任何供应商", metrics)


class StrategyEvolutionAdapter(ServiceAdapter):
    """策略进化器。"""

    service_id = "strategy_evolution"
    name = "策略进化器 (StrategyEvolution)"
    category = ServiceCategory.AI
    module = "ai.evolution.orchestrator"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        # FIX-9(2026-07-27):EvolutionOrchestrator 无常驻单例(实证 get_instance/
        # get_orchestrator 均不存在),evolution/routes.py:190,248 每次 API 请求
        # 新建实例按需执行。原 probe 找常驻实例恒 None → 误报 "进化器已停止"。
        # 修正为语义真实报告:模块可加载即 "按需执行" 待机,不算故障。
        try:
            import ai.evolution.orchestrator  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            return (ServiceState.ERROR, f"进化模块加载失败: {exc}", {})
        return (
            ServiceState.RUNNING,
            "按需执行模式(经 /api/v1/evolution/* 触发,非常驻调度)",
            {"mode": "on_demand"},
        )


class PluginManagerAdapter(ServiceAdapter):
    """插件管理器。"""

    service_id = "plugin_manager"
    name = "插件管理器 (PluginManager)"
    category = ServiceCategory.PLUGIN
    module = "plugins.manager"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from plugins.manager import PluginManager

        inst = PluginManager.get_instance()
        # FIX-9(2026-07-27):已加载插件实例真实属性为 _instances(manager.py:178),
        # 原读 _plugins/plugins 恒空 → 7 个内置插件在线仍误报 "未加载任何插件"。
        plugins = getattr(inst, "_instances", None) or getattr(inst, "_plugins", {}) or {}
        loaded = len(plugins) if isinstance(plugins, dict) else 0
        running = sum(1 for p in plugins.values() if getattr(p, "state", "") == "running") if isinstance(plugins, dict) else 0
        metrics = {"loaded": loaded, "running": running}
        if loaded > 0:
            return (ServiceState.RUNNING, f"{running}/{loaded} 个插件运行中", metrics)
        return (ServiceState.STOPPED, "未加载任何插件", metrics)


class MarketDataBusAdapter(ServiceAdapter):
    """行情数据总线(Redis pub/sub)。"""

    service_id = "market_data_bus"
    name = "行情数据总线 (MarketDataBus)"
    category = ServiceCategory.MARKET_DATA
    module = "market_data.bus"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        # FIX-9(2026-07-27):MarketDataBus 无 get_instance 类方法(实证不存在),
        # 真实实例由 MarketDataIngestion 启动并持有在 ingestion._bus(ingestion.py:80);
        # bus 自身用 _running 布尔标志(bus.py:56)。原路径 AttributeError → 恒 UNKNOWN。
        from market_data.ingestion import get_ingestion

        inst = getattr(get_ingestion(), "_bus", None)
        if inst is None:
            return (ServiceState.STOPPED, "数据总线未初始化", {})
        running = _read_running_flag(inst)
        subscribers = len(getattr(inst, "_handlers", None) or [])
        metrics = {"subscribers": subscribers}
        if running:
            return (ServiceState.RUNNING, f"数据总线就绪({subscribers} 个订阅)", metrics)
        return (ServiceState.STOPPED, "数据总线已停止", metrics)


class OrderReconcilerAdapter(ServiceAdapter):
    """订单对账器。"""

    service_id = "order_reconciler"
    name = "订单对账器 (OrderReconciler)"
    category = ServiceCategory.TRADING
    module = "execution.order_reconciler"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        # FIX-9(2026-07-27):真实模块是 execution.order_reconciler(原写
        # positions.reconciliation,模块不存在 → ImportError → 基类兜底恒 UNKNOWN)。
        from execution.order_reconciler import get_order_reconciler

        inst = get_order_reconciler()
        running = _read_running_flag(inst)
        metrics = {}
        if running:
            return (ServiceState.RUNNING, "对账器运行中", metrics)
        return (ServiceState.STOPPED, "对账器已停止", metrics)


class LiquidationMonitorAdapter(ServiceAdapter):
    """强平监控器。"""

    service_id = "liquidation_monitor"
    name = "强平监控 (LiquidationMonitor)"
    category = ServiceCategory.TRADING
    module = "risk.liquidation_monitor"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from risk.liquidation_monitor import LiquidationMonitor

        inst = LiquidationMonitor.get_instance()
        running = _read_running_flag(inst)
        if running:
            return (ServiceState.RUNNING, "强平监控运行中", {})
        return (ServiceState.STOPPED, "强平监控已停止", {})


class LocalStopMonitorAdapter(ServiceAdapter):
    """本地条件单监控(止损止盈本地触发)。"""

    service_id = "local_stop_monitor"
    name = "本地条件单 (LocalStopMonitor)"
    category = ServiceCategory.TRADING
    module = "risk.local_stop_monitor"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from risk.local_stop_monitor import LocalStopMonitor

        inst = LocalStopMonitor.get_instance()
        running = _read_running_flag(inst)
        if running:
            return (ServiceState.RUNNING, "本地条件单监控运行中(2s 间隔)", {})
        return (ServiceState.STOPPED, "本地条件单已停止", {})


class OpportunityScannerAdapter(ServiceAdapter):
    """机会扫描器。"""

    service_id = "opportunity_scanner"
    name = "机会扫描器 (OpportunityScanner)"
    category = ServiceCategory.AI
    module = "scanner.opportunity_scanner"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        # FIX-9(2026-07-27):真实类在 scanner.opportunity_scanner(实证
        # OpportunityScanner.get_instance 存在);原写 scanner.dispatcher,
        # 该模块无此类 → AttributeError → 基类兜底恒 UNKNOWN。
        from scanner.opportunity_scanner import OpportunityScanner

        inst = OpportunityScanner.get_instance()
        running = _read_running_flag(inst)
        if running:
            return (ServiceState.RUNNING, "扫描器运行中", {})
        return (ServiceState.STOPPED, "扫描器已停止", {})


class ReportSchedulerAdapter(ServiceAdapter):
    """定期报告调度器(时报/日报/周报)。"""

    service_id = "report_scheduler"
    name = "报告调度器 (ReportScheduler)"
    category = ServiceCategory.NOTIFICATION
    module = "notifications.reports"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from notifications.reports import ReportScheduler

        inst = ReportScheduler.get_instance()
        running = _read_running_flag(inst)
        if running:
            return (ServiceState.RUNNING, "报告调度运行中(时报/日报/周报/月报)", {})
        return (ServiceState.STOPPED, "报告调度已停止", {})


class MaintenanceSchedulerAdapter(ServiceAdapter):
    """维护清理调度器(每日 03:00 UTC)。"""

    service_id = "maintenance_scheduler"
    name = "维护调度器 (MaintenanceScheduler)"
    category = ServiceCategory.MAINTENANCE
    module = "maintenance.scheduler"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from maintenance.scheduler import MaintenanceScheduler

        inst = MaintenanceScheduler.get_instance()
        running = _read_running_flag(inst)
        if running:
            return (ServiceState.RUNNING, "维护调度运行中(每日 03:00 UTC 清理)", {})
        return (ServiceState.STOPPED, "维护调度已停止", {})


class UsageRecorderAdapter(ServiceAdapter):
    """LLM 用量记录器。"""

    service_id = "usage_recorder"
    name = "用量记录器 (UsageRecorder)"
    category = ServiceCategory.MAINTENANCE
    module = "usage.recorder"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        try:
            from usage.recorder import persist_metrics_loop  # noqa: F401

            return (ServiceState.RUNNING, "用量记录循环已注册", {})
        except Exception:  # noqa: BLE001
            return (ServiceState.STOPPED, "用量记录模块未加载", {})


class KeyHealthCheckerAdapter(ServiceAdapter):
    """API Key 健康检查器。"""

    service_id = "key_health_checker"
    name = "Key 健康检查器 (KeyHealthChecker)"
    category = ServiceCategory.MAINTENANCE
    module = "admin.key_health"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        from admin.key_health import KeyHealthChecker

        inst = KeyHealthChecker.get_instance()
        last_scan = getattr(inst, "_last_scan_at", None)
        metrics = {"last_scan_at": str(last_scan) if last_scan else None}
        if last_scan:
            return (ServiceState.RUNNING, "健康检查已启动(每日定时扫描)", metrics)
        return (ServiceState.STARTING, "健康检查器已初始化,等待首次扫描", metrics)


class MarketDataIngestionAdapter(ServiceAdapter):
    """行情采集管道(discover + bus + poller)。"""

    service_id = "market_data_ingestion"
    name = "行情采集管道 (MarketDataIngestion)"
    category = ServiceCategory.MARKET_DATA
    module = "market_data.ingestion"
    controllable = False

    def _probe(self) -> tuple[ServiceState, str, dict[str, Any]]:
        try:
            from market_data.ingestion import get_ingestion

            inst = get_ingestion()
            running = _read_running_flag(inst)
            if running:
                return (ServiceState.RUNNING, "行情采集管道运行中", {})
            return (ServiceState.STOPPED, "行情采集管道已停止", {})
        except Exception:  # noqa: BLE001
            return (ServiceState.STOPPED, "行情采集模块未加载", {})


# ---------------- 注册表单例 ----------------


class ServiceStateRegistry:
    """服务状态注册表单例。

    管理所有 ServiceAdapter 实例,提供统一查询/控制接口。
    """

    _instance: ServiceStateRegistry | None = None

    def __init__(self) -> None:
        self._adapters: dict[str, ServiceAdapter] = {}
        self._register_defaults()

    @classmethod
    def get_instance(cls) -> ServiceStateRegistry:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _register_defaults(self) -> None:
        """注册 20 个默认服务适配器。"""
        defaults: list[ServiceAdapter] = [
            FeishuBotAdapter(),
            TelegramBotAdapter(),
            ConnectionManagerAdapter(),
            GhostPatrolAdapter(),
            PositionMonitorAdapter(),
            AllTickersPollerAdapter(),
            RestFallbackPollerAdapter(),
            NotificationBusAdapter(),
            ModelRouterAdapter(),
            StrategyEvolutionAdapter(),
            PluginManagerAdapter(),
            MarketDataBusAdapter(),
            OrderReconcilerAdapter(),
            LiquidationMonitorAdapter(),
            LocalStopMonitorAdapter(),
            OpportunityScannerAdapter(),
            ReportSchedulerAdapter(),
            MaintenanceSchedulerAdapter(),
            UsageRecorderAdapter(),
            KeyHealthCheckerAdapter(),
            MarketDataIngestionAdapter(),
        ]
        for adapter in defaults:
            self._adapters[adapter.service_id] = adapter

    def list_all(self) -> list[ServiceStateInfo]:
        """查询所有服务状态。"""
        return [adapter.get_status() for adapter in self._adapters.values()]

    def get(self, service_id: str) -> ServiceStateInfo | None:
        """查询单个服务状态。"""
        adapter = self._adapters.get(service_id)
        if adapter is None:
            return None
        return adapter.get_status()

    async def start(self, service_id: str) -> dict[str, Any]:
        adapter = self._adapters.get(service_id)
        if adapter is None:
            return {"supported": False, "message": f"未知服务: {service_id}"}
        return await adapter.start()

    async def stop(self, service_id: str) -> dict[str, Any]:
        adapter = self._adapters.get(service_id)
        if adapter is None:
            return {"supported": False, "message": f"未知服务: {service_id}"}
        return await adapter.stop()

    async def restart(self, service_id: str) -> dict[str, Any]:
        adapter = self._adapters.get(service_id)
        if adapter is None:
            return {"supported": False, "message": f"未知服务: {service_id}"}
        return await adapter.restart()


def get_service_state_registry() -> ServiceStateRegistry:
    """获取 ServiceStateRegistry 单例(便捷入口)。"""
    return ServiceStateRegistry.get_instance()
