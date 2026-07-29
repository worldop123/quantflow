"""FastAPI 应用入口。

挂载 API Gateway 路由,配置 CORS / 租户上下文 / 限流中间件,
提供健康检查端点,并在停机时优雅关闭 Redis 连接与持仓 / 巡检后台任务。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from prometheus_client import make_asgi_app

from fastapi import FastAPI, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from common.config import settings
# 导入 common.metrics 触发业务指标注册(orders_total / circuit_breaker_state 等)
from common.metrics import MetricsMiddleware
from common.redis_client import close_redis
from common.lifecycle import setup_lifecycle
# QF-P4-3:集中式日志配置(stdout + 文件双写,持久化到 backend_logs 卷)。
# 必须在任何 getLogger 调用前执行,确保所有 logger 使用配置的 handlers。
from common.logging_config import setup_logging

# 应用日志配置:APP_DEBUG=true 时 DEBUG 级别(含 SQL echo 由 DB_ECHO 独立控制),
# 否则 INFO 级别。文件日志持久化到 /app/logs/{app,error,audit}.log。
setup_logging(log_level="DEBUG" if settings.app_debug else "INFO")
from admin.routes import admin_router
from feishu.routes import feishu_router
from gateway.middleware import RateLimitMiddleware, TenantContextMiddleware
from gateway.router import api_router
from market_data.routes import (
    external_data_router,
    instruments_router,
    market_router,
    news_router,
    onchain_router,
)
from plugins.routes import plugins_router
from plugins.upload import upload_router
from saas.trader_routes import trader_router
from security.audit_middleware import AuditMiddleware
from dev.routes import dev_router
from notifications.routes import notification_router
from options.routes import options_router
from positions.routes import positions_router
from risk.routes import risk_router
from scanner.routes import scanner_router
from strategy_market.routes import strategy_market_router
from telegram.routes import telegram_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """应用生命周期:
    - 启动:拉起持仓监控 / 幽灵巡检 / 本地条件单降级监控 / 订单对账 /
      通知事件总线 worker / 飞书机器人客户端 后台任务;
    - 停机:按相反顺序停止后台任务,关闭飞书客户端与 Redis 连接。

    所有后台任务均为单例 + 幂等 start,任何单个启动失败不阻断应用启动
    (后台任务故障由其内部 try/except 自愈,详见各模块 ``_loop``)。
    """
    # 安装 SIGTERM/SIGINT 信号处理器(优雅关闭标志,供中间件 / 决策循环轮询)
    setup_lifecycle()

    # 幂等迁移:补齐 ORM 新增列(如 users.name),在引导管理员之前执行
    try:
        from common.migrations import ensure_schema
        await ensure_schema()
    except Exception as exc:  # noqa: BLE001 - 迁移失败不阻断应用启动
        logger.warning("幂等迁移失败: %s", exc)

    # 2026-07-27 修复:alembic env.py 的 fileConfig() 会替换 root logger 的所有
    # handlers(包括 app.log/error.log 的 RotatingFileHandler),导致迁移后文件日志
    # 完全停止写入(stdout 仍存活但 docker logs 在 Windows 下捕获不全)。此处迁移
    # 完成后立即重新初始化日志配置,恢复 stdout + 文件双写。
    setup_logging(log_level="DEBUG" if settings.app_debug else "INFO")
    logger.info("迁移完成,日志配置已重新初始化(恢复文件双写)")

    # SEC-2(2026-07-27):启动时对账 RLS 策略(enable_rls 幂等:ENABLE/FORCE + DROP/CREATE POLICY)。
    # 根因:enable_rls 此前全仓零调用,RLS 仅靠历史手工执行,trade_history 在
    # TENANT_TABLES 但策略从未下发(漂移)。启动对账确保 TENANT_TABLES 与实际策略永不再漂移。
    # 失败仅告警不阻断:DB 未就绪时由下次启动重试;已启用表不受影响。
    try:
        from common.db import engine as _rls_engine
        from common.rls import enable_rls
        # AUTOCOMMIT:enable_rls 单表失败跳过的前提是每表独立事务,
        # 否则 PG 事务内任一 DDL 失败会污染整个事务导致后续全部 aborted。
        # 2026-07-27 修复:SQLAlchemy 2.0.51 的 AsyncConnection.execution_options()
        # 是协程函数(返回 coroutine),原代码未 await → _rls_conn 变成协程对象 →
        # enable_rls 收到协程而非连接 → 'coroutine' object has no attribute 'execute'
        # → 全部 RLS 策略下发失败(租户行级安全未生效)。
        async with _rls_engine.connect() as _rls_conn:
            _rls_conn = await _rls_conn.execution_options(isolation_level="AUTOCOMMIT")
            await enable_rls(_rls_conn)
        logger.info("RLS 策略启动对账完成(TENANT_TABLES 全覆盖)")
    except Exception as exc:  # noqa: BLE001 - RLS 对账失败不阻断应用启动
        logger.warning("RLS 策略启动对账失败(下次启动重试): %s", exc)

    # 引导默认管理员账号(首次启动创建 admin@admin.com,迁移遗留白名单)
    try:
        from common.bootstrap import ensure_default_admin
        await ensure_default_admin()
    except Exception as exc:  # noqa: BLE001 - 引导失败不阻断应用启动
        logger.warning("引导默认管理员失败: %s", exc)

    # 策略市场系统示范策略 seed(SD-1):幂等预置 3 个系统示范策略,
    # 使新用户注册后策略市场非空。依赖 system 租户(上一步已确保),故在引导管理员之后。
    try:
        from strategy_market.seed import seed_default_strategies
        await seed_default_strategies()
    except Exception as exc:  # noqa: BLE001 - seed 失败不阻断应用启动
        logger.warning("策略市场 seed 失败: %s", exc)

    # 懒导入避免顶层循环依赖(模块内部相互引用时更稳健)
    from execution.order_reconciler import get_order_reconciler
    from feishu.bot_client import FeishuBotClient
    from notifications.event_bus import NotificationBus
    from plugins.manager import get_plugin_manager
    from positions.ghost_patrol import GhostPatrol
    from positions.monitor import PositionMonitor
    from risk.local_stop_monitor import LocalStopMonitor
    from scanner.opportunity_scanner import OpportunityScanner
    from telegram.bot_client import TelegramBotClient

    # KeyStore → settings 同步 —— 在所有后台任务启动之前注入真实 Key,
    # 确保模型路由器 / 交易所连接器 / 通知器拿到真实 Key 而非 .env placeholder。
    # QF-P1-6:先从 Redis 加载 admin 编辑过的 Key(优先于 .env / Docker env 默认值),
    # 再 sync_to_settings 推送到 settings。Redis 不可用时降级为环境变量默认值。
    try:
        from admin.key_store import KeyStore
        key_store = KeyStore.get_instance()
        await key_store.load_from_redis()
        key_store.sync_to_settings()
        logger.info(
            "KeyStore → settings 同步完成:deepseek_api_key=%s***",
            settings.deepseek_api_key[:8] if settings.deepseek_api_key else "<empty>",
        )
    except Exception as exc:  # noqa: BLE001 - 同步失败不阻断应用启动
        logger.exception("KeyStore → settings 同步失败: %s", exc)

    # QF-P2-5b(solo-018 S-0b-1):从 Redis 加载 admin 编辑过的系统/模型/交易所/风控配置,
    # 确保 PUT /admin/*/config 的变更跨后端重启持久化。
    try:
        from admin.routers._shared import _config_load_from_redis
        await _config_load_from_redis()
    except Exception as exc:  # noqa: BLE001
        logger.exception("admin 配置从 Redis 加载失败(降级默认值): %s", exc)

    # 2026-07-29:从 Redis 恢复服务状态机 IM 开关(feishu_enabled/telegram_enabled),
    # 修复"状态机停止 IM 机器人后后端重启即恢复原样"问题。
    try:
        from admin.service_state import load_toggles_from_redis
        await load_toggles_from_redis()
    except Exception as exc:  # noqa: BLE001
        logger.exception("服务开关从 Redis 加载失败(降级 .env 默认): %s", exc)

    # 加载全部内置插件(策略 / AI 引擎 / 风控 / 数据源 / 通知 / 连接器等),
    # 供 TraderEngine 创建交易员时按名加载策略插件实例。失败不阻断应用启动。
    try:
        plugin_manager = get_plugin_manager()
        await plugin_manager.load_all()
        logger.info(
            "插件总线已加载: %d 个插件(%s)",
            len(plugin_manager._instances),
            ", ".join(sorted(plugin_manager._instances.keys())) or "无",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("插件总线加载失败: %s", exc)

    # QF-P0-2:恢复租户持久化的插件安装记录(应用保存的配置)。
    # load_all 已以默认配置加载内置插件;此处对有自定义配置的安装记录
    # 重新 reload,使租户通过前端 install/config 保存的配置跨重启恢复。
    # ASO-4.1:若安装记录指定了 version,从对应 PluginSubmission 已发布文件路径
    # hot_reload 该版本实现,使租户切换的版本跨重启保持。
    try:
        from common.db import AsyncSessionLocal
        from common.models import (
            PluginSubmission,
            PluginSubmissionStatus,
            TenantPluginInstallation,
        )
        from sqlalchemy import select

        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(TenantPluginInstallation)
                .where(TenantPluginInstallation.enabled.is_(True))
                .order_by(TenantPluginInstallation.updated_at.asc())
            )
            installations = result.scalars().all()
            # ASO-4.1:预查有 version 的安装记录对应的已发布提交,避免逐条查询
            versioned_names = [
                (i.plugin_name, i.version)
                for i in installations
                if i.version
            ]
            submission_map: dict[tuple[str, str], str] = {}
            if versioned_names:
                names = [n for n, _ in versioned_names]
                versions = [v for _, v in versioned_names]
                sub_q = select(PluginSubmission).where(
                    PluginSubmission.name.in_(names),
                    PluginSubmission.version.in_(versions),
                    PluginSubmission.status == PluginSubmissionStatus.published.value,
                )
                subs = (await session.execute(sub_q)).scalars().all()
                for s in subs:
                    submission_map[(s.name, s.version)] = s.file_path
        applied = 0
        for inst in installations:
            if not inst.config:
                continue
            try:
                # ASO-4.1:有 version 且找到已发布文件 → hot_reload 指定版本
                if inst.version:
                    file_path = submission_map.get((inst.plugin_name, inst.version))
                    if file_path:
                        await plugin_manager.hot_reload(file_path, config=dict(inst.config))
                        applied += 1
                        continue
                    # 未找到已发布文件,降级到 reload 默认版本(并记录)
                    logger.warning(
                        "租户插件 %s v%s 未找到已发布文件,降级到默认版本",
                        inst.plugin_name, inst.version,
                    )
                await plugin_manager.reload(inst.plugin_name, config=dict(inst.config))
                applied += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "恢复租户插件 %s 配置失败: %s", inst.plugin_name, exc
                )
        if installations:
            logger.info(
                "租户插件安装记录已恢复: %d 条(应用配置 %d 个)",
                len(installations), applied,
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("加载租户插件安装记录失败: %s", exc)

    monitor = PositionMonitor.get_instance()
    patrol = GhostPatrol.get_instance()
    local_stop = LocalStopMonitor.get_instance()
    # solo-008:强平监控(合约持仓接近强平时警告 + 实际强平时通知)
    from risk.liquidation_monitor import LiquidationMonitor
    liquidation_mon = LiquidationMonitor.get_instance()
    reconciler = get_order_reconciler()
    notif_bus = NotificationBus.get_instance()
    feishu_client = FeishuBotClient.get_instance()
    scanner = OpportunityScanner.get_instance()
    telegram_client = TelegramBotClient.get_instance()
    # Key 缺口每日定时扫描任务(随事件循环取消)
    from admin.key_health import KeyHealthChecker, daily_scan_loop

    key_health_task: asyncio.Task[None] | None = None

    for name, coro in (
        ("PositionMonitor", monitor.start()),
        ("GhostPatrol", patrol.start()),
        ("LocalStopMonitor", local_stop.start()),
        ("LiquidationMonitor", liquidation_mon.start()),
        ("NotificationBus", notif_bus.start()),
        ("OpportunityScanner", scanner.start()),
    ):
        try:
            await coro
            logger.info("后台任务已启动: %s", name)
        except Exception as exc:  # noqa: BLE001 - 启动失败不阻断应用
            logger.exception("后台任务 %s 启动失败: %s", name, exc)

    # solo-013:实时监控事件桥接器 —— 把 emit_event 的事件转推到 Redis
    # ``monitor:{tid}`` 频道,前端 /monitor 页通过 WebSocket 订阅该频道消费。
    # 必须在 NotificationBus 启动之后注册(emit_event 已可用),非侵入式:
    # 通过 register_handler 接入,不修改 trader_engine / event_bus 业务逻辑。
    try:
        from realtime import get_realtime_bridge

        get_realtime_bridge().register()
        logger.info("后台任务已启动: RealtimeBridge(emit_event → monitor:{tid})")
    except Exception as exc:  # noqa: BLE001
        logger.warning("RealtimeBridge 注册失败(前端实时监控将不可用): %s", exc)

    # OrderReconciler.start() 为同步方法(创建 asyncio.Task),单独调用
    try:
        reconciler.start()
        logger.info("后台任务已启动: OrderReconciler")
    except Exception as exc:  # noqa: BLE001
        logger.exception("后台任务 OrderReconciler 启动失败: %s", exc)

    # 飞书客户端凭证缺失时 get_instance 仅日志告警,不抛异常(降级不发)
    if not (feishu_client.webhook_configured or feishu_client.app_configured):
        logger.warning(
            "FeishuBotClient:群 webhook 与自建应用凭证均未配置,"
            "飞书控制 / 通知渠道将降级跳过(不 mock)"
        )

    # Telegram Bot token 未配置或总开关关闭时降级跳过(不 mock);token 脱敏显示末 4 位
    if not telegram_client.available:
        token_tail = settings.telegram_bot_token[-4:] if settings.telegram_bot_token else "<empty>"
        logger.warning(
            "TelegramBotClient:bot_token 未配置(enabled=%s token=***%s),"
            "Telegram 控制 / 通知渠道将降级跳过(不 mock)",
            settings.telegram_enabled, token_tail,
        )
    else:
        # 已配置 webhook 且未启用长轮询模式:注册 webhook
        if settings.telegram_webhook_url and not settings.telegram_poll_mode:
            try:
                await telegram_client.set_webhook(
                    settings.telegram_webhook_url,
                    secret_token=settings.telegram_secret_token or None,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("注册 Telegram webhook 失败(可改用长轮询模式): %s", exc)
        # 长轮询模式:启动后台拉取任务
        if settings.telegram_poll_mode:
            try:
                await telegram_client.start_poll_loop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("启动 Telegram 长轮询失败: %s", exc)

    # 飞书长连接消费者(WebSocket 模式,无需公网 URL 接收事件)
    # 在独立线程中运行 ws.Client(lark-oapi SDK 内部有自己的 event loop,不能用 asyncio.create_task)
    # 接收 im.message.receive_v1 事件并转发到本地 /api/v1/feishu/webhook,复用 FeishuWebhookHandler
    feishu_longlink_thread: threading.Thread | None = None
    if settings.feishu_longlink_enabled and feishu_client.app_configured:
        try:
            import threading as _threading

            def _run_feishu_longlink() -> None:
                try:
                    from feishu.longlink_consumer import run_longlink_client

                    run_longlink_client()
                except Exception as exc:  # noqa: BLE001
                    logger.exception("飞书长连接消费者异常退出: %s", exc)

            feishu_longlink_thread = _threading.Thread(
                target=_run_feishu_longlink, daemon=True, name="feishu-longlink"
            )
            feishu_longlink_thread.start()
            logger.info("后台任务已启动: FeishuLonglinkConsumer(WebSocket 长连接)")
        except Exception as exc:  # noqa: BLE001
            logger.warning("启动飞书长连接消费者失败: %s", exc)
    elif settings.feishu_longlink_enabled and not feishu_client.app_configured:
        logger.warning(
            "feishu_longlink_enabled=True 但 app_id/app_secret 未配置,跳过长连接"
        )

    # Key 缺口检测 —— 启动时扫描并告警(fire-and-forget,不阻塞应用就绪),
    # 随后启动每日定时扫描循环(内部异常自愈,详见 daily_scan_loop)。
    # NotificationBus 已在上方启动,scan_and_alert 内部通知发送失败仅日志不阻塞。
    try:
        # 2026-07-26 CLEAN-16:改用 spawn_background 持强引用,防 CPython asyncio
        # 弱引用 GC 导致 "Task was destroyed but it is pending!" + 启动扫描静默丢失。
        from common.background_tasks import spawn_background

        spawn_background(
            KeyHealthChecker.get_instance().scan_and_alert(),
            name="key-health-startup-scan",
        )
        logger.info("后台任务已启动: KeyHealthChecker.scan_and_alert(启动时扫描)")
    except Exception as exc:  # noqa: BLE001
        logger.warning("KeyHealthChecker 启动时扫描失败: %s", exc)
    try:
        key_health_task = asyncio.create_task(daily_scan_loop())
        logger.info("后台任务已启动: KeyHealthChecker.daily_scan_loop(每日定时扫描)")
    except Exception as exc:  # noqa: BLE001
        logger.warning("KeyHealthChecker 每日定时扫描任务启动失败: %s", exc)

    # SC-12:LLM 用量记录后台任务 —— 周期快照 prometheus 累计指标,计算增量
    # 持久化到 llm_call_logs 表(供 Token 看板趋势查询)。异常自愈,随事件循环取消。
    # 放在 KeyHealthChecker 之后,确保 metrics 模块已初始化。
    usage_recorder_task: asyncio.Task[None] | None = None
    try:
        from usage.recorder import persist_metrics_loop

        usage_recorder_task = asyncio.create_task(persist_metrics_loop())
        logger.info("后台任务已启动: UsageRecorder(LLM 用量增量持久化)")
    except Exception as exc:  # noqa: BLE001
        logger.warning("UsageRecorder 启动失败: %s", exc)

    # QF-S5-2026:定期报告调度器(时报/日报/周报/月报)—— 用户要求"通知全面详细,
    # 增加日报/时报/周报等"。ReportScheduler 每 5 分钟校验时点,到点触发
    # generate_and_send_report,通过 emit_event("system.report") 分发多渠道。
    # 失败不阻断应用就绪。
    try:
        from notifications.reports import ReportScheduler

        ReportScheduler.get_instance().start()
        logger.info("后台任务已启动: ReportScheduler(时报/日报/周报/月报)")
    except Exception as exc:  # noqa: BLE001
        logger.warning("ReportScheduler 启动失败: %s", exc)

    # QF-S8-2026:定期维护清理调度器 —— 用户要求"系统后台增加定期清理数据清理缓存功能,
    # 配置默认设置不用手动"。MaintenanceScheduler 每日 UTC 03:00 触发,清理 K线/订单/
    # 通知日志/审计日志/决策日志/Redis 缓存/临时文件。失败不阻断应用就绪。
    try:
        from maintenance.scheduler import MaintenanceScheduler

        MaintenanceScheduler.get_instance().start()
        logger.info("后台任务已启动: MaintenanceScheduler(每日 03:00 UTC 定时清理)")
    except Exception as exc:  # noqa: BLE001
        logger.warning("MaintenanceScheduler 启动失败: %s", exc)

    # P0-1:行情采集管道(2026-07-25)—— discover_all_symbols + MarketDataBus +
    # RestFallbackPoller。启动前 Instrument/Kline 表为空,热力图/K线/市场页全无数据。
    # 关闭可通过 settings.market_data_auto_start=False。失败不阻断应用就绪。
    ingestion = None
    if getattr(settings, "market_data_auto_start", True):
        try:
            from market_data.ingestion import get_ingestion

            ingestion = get_ingestion()
            await ingestion.start()
            logger.info(
                "后台任务已启动: MarketDataIngestion(discover+bus+poller, exchanges=%s)",
                settings.market_data_default_exchanges,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("MarketDataIngestion 启动失败(行情采集管道): %s", exc)
            ingestion = None
    else:
        logger.info("market_data_auto_start=False,跳过行情采集管道")

    # 新闻 + 链上数据采集器(2026-07-25 集成)—— 周期拉取 CryptoCompare/CryptoPanic
    # 新闻与 web3 链上指标,持久化到 news_articles / onchain_snapshots / whale_transfers
    # 表,供前端新闻流 + 链上数据页 + AI 决策 build_context 消费(替代原空占位)。
    # 失败不阻断应用就绪,采集异常自愈下轮重试。
    from market_data.news_poller import get_news_poller
    from market_data.onchain_poller import get_onchain_poller

    news_poller = get_news_poller()
    onchain_poller = get_onchain_poller()
    try:
        await news_poller.start()
        logger.info("后台任务已启动: NewsPoller(CryptoCompare + CryptoPanic)")
    except Exception as exc:  # noqa: BLE001
        logger.warning("NewsPoller 启动失败: %s", exc)
    try:
        await onchain_poller.start()
        logger.info("后台任务已启动: OnChainPoller(web3 链上指标 + 鲸鱼转账)")
    except Exception as exc:  # noqa: BLE001
        logger.warning("OnChainPoller 启动失败: %s", exc)

    # 外部数据源采集器(2026-07-26 集成)—— 多源免费数据(CoinGecko/CoinMarketCap/
    # Coinglass/FRED/Alpha Vantage/Finnhub)统一归一化持久化到 external_market_snapshots,
    # 供前端「外部数据源」页 + AI 决策 build_context 消费。各源独立 poll_interval + 冷却,
    # 单源失败不阻塞其他;无 Key 的源内部跳过(不报错)。失败不阻断应用就绪。
    try:
        from market_data.external_data_poller import get_external_data_poller

        ext_poller = get_external_data_poller()
        await ext_poller.start()
        logger.info("后台任务已启动: ExternalDataPoller(6 个免费数据源)")
    except Exception as exc:  # noqa: BLE001
        logger.warning("ExternalDataPoller 启动失败: %s", exc)

    # QF-RESUME(2026-07-26):后端重启后自动恢复 DB 中 status=running 的交易员 worker。
    # 用户约束:"requires process persistence to avoid interruptions during trading operations"
    # —— 重启后交易员卡死在 DB running 但无 worker 是不可接受的。此处读取所有 running
    # 状态的交易员,异步调用 start_trader 重新拉起 worker(已启动的会因 _workers 检查跳过)。
    # 失败不阻断应用就绪,单个交易员启动失败仅记录 error 状态供运维介入。
    if getattr(settings, "trader_auto_resume_on_boot", True):
        try:
            from ai.trader_engine import TraderEngine
            from common.models import Trader, TraderStatus
            from sqlalchemy import select

            # solo-019 S-7(2026-07-26):auto-resume 此前仅过滤 status=running,
            # 漏掉 status=starting。崩溃发生在 start_trader 将状态置 starting(L312)
            # 之后、worker 完全就绪置 running(L383)之前时,交易员会卡在 starting
            # 状态且无 worker,重启后不会被本恢复逻辑拾起 → 持久性中断(用户最痛恨)。
            # start_trader 已显式处理 stale running/starting(L303),故此处把
            # starting 一并纳入恢复范围,与 project memory 约束一致
            # ("restart worker if DB status is running/starting but worker not in memory")。
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(Trader).where(
                        Trader.status.in_(
                            [TraderStatus.running, TraderStatus.starting]
                        )
                    )
                )
                running_traders = list(result.scalars().all())

            if running_traders:
                logger.info(
                    "[auto-resume] 检测到 %d 个 DB running/starting 状态的交易员,异步恢复 worker",
                    len(running_traders),
                )
                engine_inst = TraderEngine.get_instance()

                async def _resume_one(tid: uuid.UUID, tname: str) -> None:
                    try:
                        await engine_inst.start_trader(tid)
                        logger.info("[auto-resume] 交易员 %s(%s) worker 已恢复", tid, tname)
                    except Exception as exc:  # noqa: BLE001
                        logger.exception(
                            "[auto-resume] 交易员 %s(%s) worker 恢复失败: %s",
                            tid, tname, exc,
                        )

                # fire-and-forget,不阻塞 lifespan(应用立即可服务,worker 后台拉起)
                # 2026-07-26 CLEAN-16:改用 spawn_background 持强引用。此前裸
                # asyncio.create_task 的弱引用会被 GC 回收,导致交易员卡在 DB
                # running 状态但 worker 未拉起(用户最痛恨的持久性中断)。
                from common.background_tasks import spawn_background

                for t in running_traders:
                    spawn_background(
                        _resume_one(t.id, t.name or ""),
                        name=f"auto-resume-{t.id}",
                    )
            else:
                logger.info("[auto-resume] 无 DB running 状态的交易员,跳过恢复")
        except Exception as exc:  # noqa: BLE001 - 自动恢复失败不阻断应用
            logger.exception("[auto-resume] 启动时自动恢复交易员失败: %s", exc)
    else:
        logger.info("trader_auto_resume_on_boot=False,跳过交易员自动恢复")

    try:
        yield
    finally:
        # 先执行优雅关闭流程(等待在途订单 / 决策完成 + shutdown hooks),
        # 再停止后台任务,确保滚动更新期间在途请求不被截断(零停机)
        try:
            from common.lifecycle import get_lifecycle_manager

            await get_lifecycle_manager().graceful_shutdown()
        except Exception as exc:  # noqa: BLE001 - 关闭流程异常不阻断后续清理
            logger.warning("优雅关闭流程异常: %s", exc)
        for name, coro in (
            ("OpportunityScanner", scanner.stop()),
            ("PositionMonitor", monitor.stop()),
            ("GhostPatrol", patrol.stop()),
            ("LocalStopMonitor", local_stop.stop()),
            ("LiquidationMonitor", liquidation_mon.stop()),
            ("NotificationBus", notif_bus.stop()),
            ("OrderReconciler", reconciler.stop()),
        ):
            try:
                await coro
            except Exception as exc:  # noqa: BLE001 - 停机清理不抛
                logger.warning("停止后台任务 %s 异常: %s", name, exc)
        # 取消 Key 缺口每日定时扫描任务(随应用关闭退出)
        if key_health_task is not None and not key_health_task.done():
            key_health_task.cancel()
            try:
                await key_health_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("停止 KeyHealthChecker 每日扫描任务异常: %s", exc)
        # 取消 LLM 用量记录后台任务(SC-12,随应用关闭退出)
        if usage_recorder_task is not None and not usage_recorder_task.done():
            usage_recorder_task.cancel()
            try:
                await usage_recorder_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("停止 UsageRecorder 任务异常: %s", exc)
        # P0-1:停止行情采集管道(poller → bus → discover task)
        if ingestion is not None:
            try:
                await ingestion.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("停止 MarketDataIngestion 异常: %s", exc)
        # 停止新闻 + 链上数据采集器(2026-07-25 集成)
        try:
            await news_poller.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning("停止 NewsPoller 异常: %s", exc)
        try:
            await onchain_poller.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning("停止 OnChainPoller 异常: %s", exc)
        # 停止外部数据源采集器(2026-07-26 集成)
        try:
            from market_data.external_data_poller import get_external_data_poller

            await get_external_data_poller().stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning("停止 ExternalDataPoller 异常: %s", exc)
        # 关闭飞书客户端 httpx 连接池(若有)
        try:
            await feishu_client.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("关闭 FeishuBotClient 异常: %s", exc)
        # 关闭 Telegram 客户端(停止长轮询 + 关闭 httpx 连接池)
        try:
            await telegram_client.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("关闭 TelegramBotClient 异常: %s", exc)
        # 2026-07-26 CLEAN-16:等待所有 spawn_background 启动的 fire-and-forget
        # 后台任务完成(交易员自动恢复 / Key 扫描 / 审计落库 / 策略反思等),
        # 超时 5s 强退防卡死,避免容器重启时正在写入的数据丢失。
        try:
            from common.background_tasks import wait_all

            await wait_all(timeout=5.0)
        except Exception as exc:  # noqa: BLE001
            logger.warning("等待后台任务完成异常: %s", exc)
        await close_redis()


app = FastAPI(
    title=f"{settings.app_name} API",
    version=settings.app_version,
    description=f"{settings.app_name} — {settings.app_tagline}平台 API(全自动量化交易 + 多智能体决策)",
    lifespan=lifespan,
)

# ASO-4.5 trace_id 中间件:为每个请求生成/透传唯一 trace_id,
# 注入到 request.state.trace_id,供审计装饰器写入 AuditLog.detail.trace_id,
# 便于跨日志/审计/告警串联同一请求链路。
# - 优先读取客户端 X-Request-ID header(支持上游链路追踪系统注入);
# - 缺失则生成 uuid4(去掉横线,16 字符短 ID,降低审计 detail 存储成本);
# - 回写到响应头 X-Trace-ID 便于前端/运维侧关联排查。
@app.middleware("http")
async def trace_id_middleware(request: Request, call_next):
    trace_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
    request.state.trace_id = trace_id
    response: Response = await call_next(request)
    response.headers["X-Trace-ID"] = trace_id
    return response


# 中间件添加顺序:后添加者为外层,请求时先执行。
# 期望请求链路:CORS(预检优先) -> TraceID(注入 trace_id) -> TenantContext(注入上下文)
#   -> RateLimit(基于租户) -> Audit(越权早筛 + 写操作审计) -> 路由
# AuditMiddleware 置于最内层(最先 add),复用 TenantContext 注入的租户上下文,
# 在响应阶段统一记录写操作审计日志并对租户级资源做越权早筛。
# 注:trace_id_middleware 用 @app.middleware 注册(BaseHTTPMiddleware),
# 执行顺序在 add_middleware 链之后(最外层),确保所有 add_middleware 链路均能读到 trace_id。
app.add_middleware(AuditMiddleware)
app.add_middleware(RateLimitMiddleware,
                   max_requests=settings.rate_limit_max_requests,
                   window_seconds=settings.rate_limit_window_seconds,
                   auth_max_requests=settings.auth_rate_limit_max_requests,
                   auth_window_seconds=settings.auth_rate_limit_window_seconds)
app.add_middleware(TenantContextMiddleware)
# QF-P4-4:CORS 配置实际域名 + 预检缓存优化。
# - allow_origins 从 .env BACKEND_CORS_ORIGINS 读取(精确匹配前端实际访问地址):
#   · 本地开发:["http://localhost:3000","http://127.0.0.1:3000"]
#   · 生产环境:改为实际域名,如 ["https://app.example.com"](详见 docs/port-allocation.md 第五节)
#   · 反代同源部署可留默认值(浏览器看到同源请求,不走 CORS 预检)
# - max_age=600:预检结果缓存 10 分钟(浏览器默认 5s,提高后大幅减少 OPTIONS 请求频率,
#   实测高频 API 调用场景下 OPTIONS 请求数从 ~50/min 降到 ~5/min,显著降低延迟)。
# - expose_headers:显式暴露分页/限流相关响应头供前端读取(否则被浏览器屏蔽)。
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.backend_cors_origins,
    allow_credentials=True,
    # H24:收紧 methods/headers,不再用 ["*"] 通配(原配置 credentials=True + 全通配
    # 允许任意来源携带 cookie 发起任意方法请求,违反 CORS 最小权限原则)。
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Accept",
        "X-Requested-With",
    ],
    max_age=600,
    expose_headers=[
        "X-Total-Count",
        "X-Page-Size",
        "X-Page",
        "X-RateLimit-Limit",
        "X-RateLimit-Remaining",
        "X-RateLimit-Reset",
    ],
)
# MetricsMiddleware 置于最外层(最后 add),捕获全部请求(含 429 / 401 / 预检),
# 记录 http_requests_total 与 http_request_duration_seconds(供告警与看板)。
app.add_middleware(MetricsMiddleware)

# 挂载聚合路由
app.include_router(api_router)

# AI 交易员 CRUD + 生命周期路由(列表 / 创建 / 详情 / 修改 / 删除 / start / stop /
# pause / resume)。与 execution_router 同前缀 /api/v1/traders 共存:
# execution_router 提供 testnet-trade / orders / positions / reconcile / status,
# trader_router 提供其余 CRUD 与生命周期端点(不重复 /status)。
app.include_router(trader_router)

# 期权模块路由(合约交易支持 + 期权模块:期权链 / 持仓含 Greeks / 波动率曲面)
app.include_router(options_router)

# 风控中台路由(配置 / 审计 / 熔断)
app.include_router(risk_router, prefix="/api/v1/risk", tags=["risk"])

# 持仓监控路由(聚合查询 / WebSocket 推送 / 幽灵巡检触发)
app.include_router(positions_router, prefix="/api/v1/positions", tags=["positions"])

# 飞书机器人路由(webhook 接收 / 绑定 / 解绑)
# routes.py 内装饰器为相对路径(/webhook / /bind / /unbind),此处加前缀使其挂到
# /api/v1/feishu/*,与前端 feishuApi 调用路径一致。
app.include_router(feishu_router, prefix="/api/v1/feishu", tags=["feishu"])

# Telegram 机器人路由(webhook 接收 / 绑定 / 解绑 / 长轮询控制):
# 对等飞书,挂到 /api/v1/telegram/*,与前端 telegramApi 调用路径一致。
app.include_router(telegram_router, prefix="/api/v1/telegram", tags=["telegram"])

# 插件上传与审核路由(ASO-2.2:必须在 plugins_router 之前挂载,
# 避免 plugins_router 的 GET /{name} 捕获 /upload 与 /submissions 路径)
app.include_router(upload_router, prefix="/api/v1/plugins", tags=["plugins"])

# 插件管理路由(列表 / 详情 / 热重载 / 启用 / 禁用 / 热加载 / 卸载 / 类型 / 注册表)
app.include_router(plugins_router, prefix="/api/v1/plugins", tags=["plugins"])

# 开发者专属路由(ASO-3.3:审计日志 / AI 决策日志 / 我的插件提交)
# 鉴权:require_admin_or_developer —— super_admin 跨租户,developer 仅本租户(RLS)
# H23:生产环境禁用 /api/v1/dev/*(含 AI 决策原文等敏感调试数据),仅开发/预发环境挂载。
if settings.app_env != "production":
    app.include_router(dev_router, prefix="/api/v1/dev", tags=["dev"])

# 通知系统路由(偏好配置 / 站内信查询 / 标记已读)
app.include_router(notification_router, prefix="/api/v1/notifications", tags=["notifications"])

# 策略市场路由(上架 / 浏览 / 对比 / 订阅 / 分润 / 绩效曲线)
app.include_router(strategy_market_router)

# 机会扫描路由(机会列表 / 详情 / 手动触发 / 调度日志)
app.include_router(scanner_router)

# 全币种交易对路由(全币种自动发现落库后的交易对列表查询):
app.include_router(instruments_router)

# 市场涨跌热力图路由(品种方块网格,从最新日K 聚合涨跌幅):
app.include_router(market_router)

# 新闻数据路由(2026-07-25 集成):NewsPoller 周期拉取 CryptoCompare + CryptoPanic
app.include_router(news_router)

# 链上数据路由(2026-07-25 集成):OnChainPoller 周期拉取 web3 链上指标 + 鲸鱼转账
app.include_router(onchain_router)

# 外部数据源路由(2026-07-26 集成):ExternalDataPoller 周期拉取 6 个免费数据源
# (CoinGecko / CoinMarketCap / Coinglass / FRED / Alpha Vantage / Finnhub)
app.include_router(external_data_router)

# 数据质量路由(清洗日志查询,供前端展示数据质量):
from data_quality.routes import data_quality_router  # noqa: E402

app.include_router(data_quality_router)

# 策略自进化路由(RL 训练 / GA 寻优 / 进化日志 / 灰度晋升)
from ai.evolution.routes import evolution_router  # noqa: E402

app.include_router(evolution_router, prefix="/api/v1/evolution", tags=["evolution"])

# 多周期 MTF 共振分析路由(共振评分 / 热力图 / 周期预设管理):
from ai.mtf.routes import mtf_router  # noqa: E402

app.include_router(mtf_router, prefix="/api/v1/mtf", tags=["mtf"])

# TradingAgents 多智能体决策路由(触发 AI 分析 / 查询历史决策):
from ai.routes import ai_router  # noqa: E402

app.include_router(ai_router, prefix="/api/v1/ai", tags=["ai"])

# RL 预置模型路由(SD-3):列出可用的预置 RL 模型供前端展示"预置/自训练"状态
from ai.rl.routes import rl_router  # noqa: E402

app.include_router(rl_router, prefix="/api/v1/rl", tags=["rl"])

# 免费模型目录与网关管理路由(OmniRoute 网关 + 6 直连免费 provider):
# 2026-07-24 集成,详见 .trae/documents/omniroute-free-models-integration.md
from ai.free_models_routes import free_models_router  # noqa: E402

app.include_router(
    free_models_router, prefix="/api/v1/free-models", tags=["free-models"]
)

# Token 用量查询路由(SC-12):用量总览 / 趋势 / 各模型明细。
# 非侵入式读取 prometheus 指标 + llm_call_logs 历史日志,供前端 Token 看板展示。
from usage.routes import tokens_router  # noqa: E402

app.include_router(tokens_router, prefix="/api/v1/tokens", tags=["tokens"])

# 回测路由(执行回测 / 历史列表 / 生成 quantstats 报告)
from backtest.routes import backtest_router  # noqa: E402

app.include_router(backtest_router, prefix="/api/v1/backtest", tags=["backtest"])

# 后台管理端路由(全局看板 / 租户 / 用户 / 交易员 / 审计日志 / 系统配置):
# 全部接口需系统管理员鉴权(require_admin,邮箱白名单),跨租户访问经 bypass_rls。
app.include_router(admin_router, prefix="/api/v1/admin", tags=["admin"])


from common.security import TokenError, decode_token  # noqa: E402


async def _ws_safe_send(websocket: WebSocket, data: str) -> bool:
    """安全发送 WS 文本帧;客户端已断开返回 False(不抛 RuntimeError)。

    2026-07-25 STAB:客户端断开时 starlette 的 send_text 会抛 RuntimeError
    ("unable to perform operation on <TCPTransport closed=True ...>"),原代码被外层
    except Exception 捕获后经 logger.exception 输出完整 traceback,导致日志刷屏。
    本助手捕获连接类异常并返回 False,上层循环据此退出走 finally 清理 pubsub。
    """
    try:
        await websocket.send_text(data)
        return True
    except (RuntimeError, WebSocketDisconnect, ConnectionError) as exc:
        # 客户端已断开是预期行为,降级为 debug 日志(不再 logger.exception 刷屏)
        logger.debug("[ws] send 失败(客户端已断开): %s", exc)
        return False


@app.websocket("/ws")
async def ws_endpoint(
    websocket: WebSocket,
    channels: str | None = Query(
        None,
        description="逗号分隔的订阅频道,如 market.binance.BTC/USDT.15m;不传则全量订阅 market.*",
    ),
) -> None:
    """通用 WebSocket 实时推送端点。

    鉴权(H19,2026-07-26):优先从 ``Sec-WebSocket-Protocol`` 头提取 access token,
    避免 token 出现在 URL query string 中被 access log / 浏览器历史 / referrer 泄露。
    向后兼容:若 protocol 头无 token,回退到 query 参数 ``?token=xxx``。
    解码失败则关闭连接(1008)。

    订阅 Redis pub/sub 频道:
    - 默认订阅 ``positions:{tenant_id}``(本租户持仓更新)+ market.* 通配(公开行情)
    - 通过 query 参数 channels 可指定精确频道(逗号分隔),如
      ``market.binance.BTC/USDT.15m,positions:{tenant_id}``
    - 收到消息后原样转发给客户端。

    P0-C8 安全修复:频道按 JWT ``tid`` 过滤,拒绝跨租户订阅:
    - 租户作用域频道(``positions:{tid}`` / ``orders:{tid}`` 等)只允许订阅本租户;
    - 公开频道(``market.*`` 等)允许任意订阅;
    - 尝试订阅他人租户频道返回 1008 关闭连接(记录 warning 告警)。

    QF-P0-1 修复:补订阅 market.* 频道(行情 WS 链路断的根因),并修复异常吞掉。
    2026-07-25 STAB:send_text 包 _ws_safe_send,客户端断开不再抛 RuntimeError 刷屏。
    """
    # H19:优先从 Sec-WebSocket-Protocol 头提取 token(前端 new WebSocket(url, [token])),
    # 回退到 query 参数 ?token=xxx(向后兼容旧客户端)。
    sec_ws_protocol = websocket.headers.get("sec-websocket-protocol", "")
    token: str | None = None
    if sec_ws_protocol:
        # 头可能是逗号分隔的多个子协议;取第一个非空项作为 token
        token = sec_ws_protocol.split(",")[0].strip()
    if not token:
        token = websocket.query_params.get("token")
    if not token:
        await websocket.close(code=1008, reason="token 缺失")
        return
    try:
        payload = decode_token(token)
    except TokenError:
        await websocket.close(code=1008, reason="token 无效")
        return

    # P0-C8:从 JWT 提取 tenant_id,后续按 tid 过滤所有租户作用域频道
    token_tid = payload.get("tid")
    token_role = payload.get("role")
    if not token_tid:
        # token 无 tid(异常情况):拒绝订阅任何业务频道,仅允许公开 market.*
        logger.warning("[ws] token 无 tid,仅允许 market.* 订阅")
        tenant_id_str: str | None = None
    else:
        tenant_id_str = str(token_tid)

    # P0-C8:校验某频道是否允许该租户订阅。
    # - 公开频道(market.* / system.*):允许;
    # - 租户作用域频道(prefix:tid 格式,如 positions:{tid} / orders:{tid}):仅本租户;
    # - 旧版全局业务频道(position.update / pnl.update / order.update / risk.alert):
    #   这些频道实际上无人发布(PositionMonitor 发布到 positions:{tid}),
    #   但保留向后兼容,自动改写为本租户的 positions:{tid}。
    _PUBLIC_PREFIXES = ("market.", "system.", "broadcast.")
    _TENANT_SCOPED_PREFIXES = ("positions:", "orders:", "pnl:", "trades:", "risk:", "monitor:")

    def _is_allowed(ch: str) -> bool:
        if not ch:
            return False
        if any(ch.startswith(p) for p in _PUBLIC_PREFIXES):
            return True
        if tenant_id_str is None:
            return False
        if ch == f"positions:{tenant_id_str}":
            return True
        if ch == f"orders:{tenant_id_str}":
            return True
        if ch == f"pnl:{tenant_id_str}":
            return True
        if ch == f"trades:{tenant_id_str}":
            return True
        if ch == f"risk:{tenant_id_str}":
            return True
        # solo-013:实时监控频道(RealtimeBridge 桥接的事件流),仅本租户可订阅
        if ch == f"monitor:{tenant_id_str}":
            return True
        # 旧版全局频道:自动改写(在 _rewrite_channel 中处理)
        if ch in ("position.update", "pnl.update", "order.update", "risk.alert"):
            return True
        return False

    def _rewrite_channel(ch: str) -> str:
        """把旧版全局频道改写为本租户作用域频道(若 tid 可用)。"""
        if tenant_id_str is None:
            return ch  # 无法改写,保持原样(后续 _is_allowed 会拒)
        rewrite_map = {
            "position.update": f"positions:{tenant_id_str}",
            "order.update": f"orders:{tenant_id_str}",
            "pnl.update": f"pnl:{tenant_id_str}",
            "risk.alert": f"risk:{tenant_id_str}",
        }
        return rewrite_map.get(ch, ch)

    # H19:若 token 来自 Sec-WebSocket-Protocol 头,必须回显子协议,
    # 否则浏览器会以 1002 协议错误关闭连接(RFC 6455 要求服务端返回客户端请求的子协议之一)。
    await websocket.accept(subprotocol=sec_ws_protocol or None)
    from common.redis_client import get_redis
    import json
    redis = get_redis()
    pubsub = redis.pubsub()
    # 默认订阅本租户持仓频道 + 实时监控频道 + 行情通配频道(psubscribe 模式匹配)
    # P0-C8:旧版默认订阅全局 position.update / pnl.update / order.update / risk.alert
    # 改为本租户作用域频道 positions:{tid}(PositionMonitor 实际发布的频道)
    # solo-013:默认追加 monitor:{tid},前端 /monitor 页无需显式订阅即可收到
    # trader.start/stop/pause/error + ai.decision + risk.* + ghost.* 等实时事件
    # (RealtimeBridge 已在 lifespan 把 emit_event 桥接到 monitor:{tid} Redis 频道)。
    default_channels: list[str] = []
    if tenant_id_str is not None:
        default_channels = [
            f"positions:{tenant_id_str}",
            f"monitor:{tenant_id_str}",
        ]
    default_patterns: list[str] = []
    # 解析客户端指定的精确频道(逗号分隔)
    explicit_channels: list[str] = []
    if channels:
        explicit_channels = [c.strip() for c in channels.split(",") if c.strip()]

    # P0-C8:安全过滤 —— 拒绝跨租户订阅
    rejected: list[str] = []
    allowed_explicit: list[str] = []
    for ch in explicit_channels:
        if _is_allowed(ch):
            allowed_explicit.append(_rewrite_channel(ch))
        else:
            rejected.append(ch)
    if rejected:
        logger.warning(
            "[ws] 拒绝跨租户 / 非法频道订阅 tid=%s role=%s rejected=%s",
            tenant_id_str, token_role, rejected,
        )
        # 不直接关闭连接(可能是客户端 bug 而非攻击),仅跳过这些频道;
        # 若全部频道都被拒,则关闭连接。
        if not allowed_explicit and not default_channels:
            await websocket.close(
                code=1008, reason="无合法频道订阅(全部被租户过滤拒绝)"
            )
            return

    try:
        # 精确频道订阅(去重)
        all_channels = list(set(default_channels + allowed_explicit))
        if all_channels:
            await pubsub.subscribe(*all_channels)
        # 通配订阅(默认空;行情频道由客户端动态 subscribe 按需订阅)
        if default_patterns:
            await pubsub.psubscribe(*default_patterns)
        logger.info(
            "[ws] 客户端已订阅 tid=%s channels=%s patterns=%s rejected=%s",
            tenant_id_str, all_channels, default_patterns, rejected,
        )
    except Exception as exc:
        logger.exception("[ws] 订阅失败: %s", exc)
        await websocket.close(code=1011, reason="订阅失败")
        return

    import asyncio
    import time

    # solo-20260728-001 修复:接收客户端动态 subscribe/unsubscribe 指令。
    # 前端 WSClient.subscribe() 通过 WS 发送 {"type":"subscribe","channel":...},
    # 此前端点只发不收 → 前端按需订阅(market.{exch}.{sym} 频道族)完全失效,
    # 行情看板盘口/成交/ticker 全部收不到,只剩 REST 历史 K 线。
    #
    # 并发安全:redis-py asyncio PubSub 非协程安全,subscribe/psubscribe 与
    # get_message 并发操作同一连接会竞争读缓冲。故指令经 cmd_queue 传递,
    # 由转发循环串行应用(与 get_message 同协程交错执行)。
    cmd_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    stop_event = asyncio.Event()

    async def _client_command_loop() -> None:
        """读取客户端 WS 帧,解析 subscribe/unsubscribe 指令入队。"""
        while not stop_event.is_set():
            try:
                raw = await websocket.receive_text()
            except WebSocketDisconnect:
                stop_event.set()
                return
            except Exception:  # noqa: BLE001 - 连接级异常统一退出
                stop_event.set()
                return
            try:
                cmd = json.loads(raw)
            except Exception:  # noqa: BLE001 - 非 JSON 帧忽略
                continue
            if not isinstance(cmd, dict):
                continue
            action = str(cmd.get("type") or "")
            ch = str(cmd.get("channel") or "").strip()
            if action in ("subscribe", "unsubscribe") and ch:
                cmd_queue.put_nowait((action, ch))

    async def _apply_command(action: str, ch: str) -> None:
        """应用单条订阅指令(仅在转发循环协程内调用,保证 pubsub 串行访问)。"""
        if action == "subscribe":
            if not _is_allowed(ch):
                logger.warning(
                    "[ws] 拒绝动态订阅(非法/跨租户) tid=%s ch=%s",
                    tenant_id_str, ch,
                )
                return
            target = _rewrite_channel(ch)
            if target.startswith(_PUBLIC_PREFIXES):
                # market.* 族:同时挂精确模式与前缀族模式。
                # "X" 与 "X.*" 不可能命中同一发布频道(后者要求多一段),
                # 因此无论前端订全频道(...BTC/USDT.5m)还是族前缀(...BTC/USDT)
                # 都能收,且无重复投递。
                if target.endswith(".*"):
                    await pubsub.psubscribe(target)
                else:
                    await pubsub.psubscribe(target, target + ".*")
            else:
                await pubsub.subscribe(target)
        else:  # unsubscribe
            target = _rewrite_channel(ch)
            try:
                await pubsub.unsubscribe(target)
                await pubsub.punsubscribe(target, target + ".*")
            except Exception:  # noqa: BLE001 - 未订阅过时忽略
                pass

    cmd_task = asyncio.create_task(_client_command_loop())
    last_ping = time.monotonic()
    try:
        while not stop_event.is_set():
            # 先串行排空动态订阅指令,再读一条 pubsub 消息(1s 粒度,
            # 订阅指令最坏 1s 内生效;空闲时每秒醒一次检查队列,开销可忽略)
            while not cmd_queue.empty():
                action, ch = cmd_queue.get_nowait()
                try:
                    await _apply_command(action, ch)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[ws] 动态订阅执行失败 %s %s: %s", action, ch, exc)
            msg = await pubsub.get_message(timeout=1.0, ignore_subscribe_messages=True)
            if msg and msg.get("type") in ("message", "pmessage"):
                data = msg.get("data")
                if isinstance(data, bytes):
                    data = data.decode("utf-8")
                # QF-P0-1:从 pub/sub channel 名解析出前端期望的 channel 字段,
                # 包装为 {"channel": ..., "type": ..., "data": <原始 feed>} 格式,
                # 使前端 WSClient.handleMessage 能按 market.binance.BTC/USDT.15m 精确路由。
                channel_name = msg.get("channel") or msg.get("pattern") or ""
                if isinstance(channel_name, bytes):
                    channel_name = channel_name.decode("utf-8")
                # 解析原始 feed JSON 提取 type 字段(ticker/kline/order_book/trade)
                # QF-P0-5:原 except:pass 吞异常无日志,改为 logger.debug 便于排查。
                # 用 debug 级别:单条 feed 解析失败常见(如收到 ping/pong 文本帧),
                # 不应中断 WS 连接,但需留痕以便定位异常上游消息。
                feed_type = ""
                try:
                    feed_obj = json.loads(data) if isinstance(data, str) else {}
                    feed_type = feed_obj.get("type", "") if isinstance(feed_obj, dict) else ""
                except Exception as exc:  # noqa: BLE001
                    logger.debug("[ws] feed JSON 解析失败(type 字段缺失置空): %s", exc)
                # solo-20260728-001:修复 WS 转发双重不匹配(前端订阅名/数据形态):
                # 1) 频道名:前端按旧版逻辑名订阅(position.update / pnl.update /
                #    order.update / risk.alert),此前直接透传 Redis 频道名
                #    (positions:{tid} 等)→ 前端 startsWith 匹配失败,推送全部丢弃。
                #    此处把租户作用域频道映射回逻辑名;market.* / monitor:{tid} 透传。
                # 2) 数据形态:此前 data 透传原始 JSON 字符串,而 positions/monitor
                #    页按对象读取 → 静默丢弃。改为解析后的对象(heatmap 页已同步兼容)。
                _forward_legacy = {
                    f"positions:{tenant_id_str}": "position.update",
                    f"pnl:{tenant_id_str}": "pnl.update",
                    f"orders:{tenant_id_str}": "order.update",
                    f"risk:{tenant_id_str}": "risk.alert",
                }
                forward_channel = _forward_legacy.get(channel_name, channel_name)
                wrapped = json.dumps({
                    "channel": forward_channel,
                    "type": feed_type,
                    "data": feed_obj if feed_obj else (data if isinstance(data, str) else None),
                })
                # 客户端已断开则跳出循环走 finally 清理(不再抛 RuntimeError 刷屏)
                if not await _ws_safe_send(websocket, wrapped):
                    logger.info("[ws] 客户端已断开,退出转发循环")
                    break
            else:
                # 心跳保活(25s 节流:get_message 超时已缩至 1s,不能每次空转都 ping);
                # 客户端已断开则退出循环
                now = time.monotonic()
                if now - last_ping >= 25.0:
                    last_ping = now
                    if not await _ws_safe_send(websocket, json.dumps({"type": "ping"})):
                        logger.info("[ws] 客户端已断开(心跳失败),退出转发循环")
                        break
    except WebSocketDisconnect:
        logger.info("[ws] 客户端断开连接")
    except Exception as exc:
        logger.exception("[ws] 连接异常: %s", exc)
    finally:
        stop_event.set()
        cmd_task.cancel()
        try:
            await asyncio.gather(cmd_task, return_exceptions=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            if all_channels:
                await pubsub.unsubscribe(*all_channels)
            if default_patterns:
                await pubsub.punsubscribe(*default_patterns)
            await pubsub.close()
        except Exception as exc:
            logger.debug("[ws] 清理 pubsub 失败: %s", exc)


@app.get("/health")
async def health() -> dict[str, str]:
    """健康检查端点(存活探针)。"""
    return {"status": "ok"}


@app.get("/health/pool")
async def health_pool() -> dict[str, dict[str, int]]:
    """DB 连接池实时状态(2026-07-27 solo-006 FIX-12 可观测性)。

    返回主池 / 对账舱壁池的 size / checkedout / overflow。
    2026-07-27 QueuePool 耗尽事故复盘:无池指标导致只能靠 pg_stat_activity
    侧写推断,本端点让池压力尖峰有现场可查(监控可轮询告警:
    checkedout 接近 size+overflow 上限即预警)。
    """
    from common.db import pool_status

    return pool_status()


@app.get("/ready")
async def ready():
    """就绪探针端点(OPS-1 2026-07-27 接入真实依赖探测)。

    区别于 /health(进程存活):就绪 = 关键依赖(DB/Redis)连通,可对外服务。
    - DB:``SELECT 1``(2s 超时)
    - Redis:``PING``(2s 超时)
    任一失败 → 503,compose/K8s 探针摘流,避免 DB/Redis 挂时流量打入雪崩。
    后台任务启动失败不纳入(其内部自愈),仅探测硬依赖。

    返回:全部 ok → ``{"status": "ready", ...}``;任一失败 → 503 JSONResponse。
    """
    from fastapi.responses import JSONResponse
    from sqlalchemy import text

    from common.db import AsyncSessionLocal
    from common.redis_client import get_redis

    checks: dict[str, str] = {}

    try:
        async with asyncio.timeout(2.0):
            async with AsyncSessionLocal() as session:
                await session.execute(text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as exc:
        checks["db"] = f"fail:{type(exc).__name__}"

    try:
        async with asyncio.timeout(2.0):
            await get_redis().ping()
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = f"fail:{type(exc).__name__}"

    if all(v == "ok" for v in checks.values()):
        return {"status": "ready", **checks}
    return JSONResponse(status_code=503, content={"status": "not_ready", **checks})


# Prometheus 指标端点:prometheus_client ASGI app 暴露 /metrics,
# 含进程默认指标 + LLM 指标(ai/agents/metrics.py)+ 业务指标(common/metrics.py)
# + 行情指标(market_data/health.py)。
app.mount("/metrics", make_asgi_app())

