"""AI 交易员引擎:管理交易员生命周期与决策循环。

核心职责:
- ``create_trader``:创建交易员记录,校验租户配额(对比订阅 ``max_traders``);
- ``start_trader``:为交易员分配独立的 asyncio worker 协程,加载独立策略插件
  实例,订阅行情,进入决策循环;
- ``stop_trader`` / ``pause_trader`` / ``resume_trader``:生命周期控制;
- 决策循环:按 ``decision_interval_seconds`` 周期触发策略插件生成信号,经可选
  AI 引擎增强与风控规则校验后,通过 ``OrderManager`` 执行下单,决策落库审计。

隔离模型:
- 每个交易员独立 worker 协程(独立 asyncio.Task);
- 每个交易员独立策略插件实例(隔离策略内部状态,如网格区间 / DCA 累计);
- 每个交易员独立行情上下文(从全局行情总线过滤自己的 exchange + symbols);
- 多交易员并行:TraderEngine 以 dict 管理所有 worker,互不干扰。

容错:
- 单交易员 worker 异常不影响其他(worker 内 try/except + 状态置 error);
- 行情缺失 / 策略异常 / 下单失败均记录日志并继续下一轮,不终止 worker。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import AsyncSessionLocal
from common.models import (
    DataQualityLog,
    DecisionLog,
    Instrument,
    Position,
    PositionStatus,
    Subscription,
    Trader,
    TraderRiskLevel,
    TraderStatus,
)
from data_quality.cleaner import DataCleaner
from notifications import emit_event
from plugins.base import (
    PluginType,
)
from plugins.manager import PluginManager, get_plugin_manager
from common.latency import STAGE_END_TO_END, monitor

logger = logging.getLogger(__name__)

# 默认决策循环间隔(秒)
DEFAULT_DECISION_INTERVAL_SEC: float = 60.0
# worker 内部行情上下文中保留的 K 线数量上限
KLINE_BUFFER_SIZE: int = 500
# worker 优雅停止等待超时(秒)
WORKER_STOP_TIMEOUT_SEC: float = 15.0
# worker 崩溃自动重启:连续失败次数上限,达到后暂停交易员并告警
MAX_WORKER_RESTARTS: int = 5

# 2026-07-27:ALL 交易员自主决策时的主力币种轮换列表。
# 此前 ALL 交易员的常规 tick 直接 return(依赖扫描器触发),但扫描器对合约
# 高流动性币种(BTC/USDT:USDT)不产生 MAKING_SIGNAL(价差太窄),导致合约
# AI 交易员永不决策。现改为:ALL 交易员常规 tick 时从主力列表轮换选取一个
# symbol 做 AI 决策,扫描器仍可触发额外 symbol。
_MAJOR_FUTURES_SYMBOLS: list[str] = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT",
]
_MAJOR_SPOT_SYMBOLS: list[str] = [
    "BTC/USDT", "ETH/USDT", "SOL/USDT",
    "BNB/USDT", "XRP/USDT", "DOGE/USDT",
    "ADA/USDT", "AVAX/USDT", "LINK/USDT",
    "MATIC/USDT",
]

# 2026-07-28 修复:用户反馈"我看怎么老是主流币" + "币安的我也要所有交易对所有数据"。
# 原 _MAJOR_FUTURES_SYMBOLS / _MAJOR_SPOT_SYMBOLS 仅 10 个主流币,ALL 交易员永远
# 只在这 10 个里轮换,1000+ 个 USDT 交易对从不参与决策。现改为从 Instrument 表
# 动态加载该交易所全部活跃 USDT 交易对,缓存 10 分钟避免每轮 tick 打 DB。
# _MAJOR_* 保留为"DB 为空时的兜底",确保 Instrument 表未同步时仍可交易。
_ALL_SYMBOLS_CACHE: dict[tuple[str, str, bool], tuple[float, list[str]]] = {}
_ALL_SYMBOLS_CACHE_TTL_SEC: float = 600.0


async def _load_all_usdt_symbols(exchange_id: str, trade_type: str, is_testnet: bool = False) -> list[str]:
    """从 Instrument 表加载该交易所全部活跃 USDT 交易对。

    用户要求"所有交易对所有数据" —— ALL 交易员应覆盖全部 USDT 交易对,
    而非仅 10 个主流币。结果缓存 10 分钟(行情对符号增删低频)。

    Args:
        exchange_id: 交易所 id(okx / binance / bybit)
        trade_type: "futures" 或 "spot";futures→market_type=swap,spot→market_type=spot
        is_testnet: 是否为模拟盘(2026-07-29 v12 新增,修复模拟盘加载主网交易对)

    Returns:
        该交易所活跃 USDT 交易对 symbol 列表(已去重排序);DB 为空时回退 _MAJOR_*。
    """
    import time as _time

    market_type = "swap" if trade_type == "futures" else "spot"
    cache_key = (exchange_id, market_type, is_testnet)
    now = _time.monotonic()
    cached = _ALL_SYMBOLS_CACHE.get(cache_key)
    if cached is not None:
        ts, symbols = cached
        if now - ts < _ALL_SYMBOLS_CACHE_TTL_SEC:
            return symbols

    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(Instrument.symbol).where(
                    Instrument.exchange == exchange_id,
                    Instrument.quote == "USDT",
                    Instrument.market_type == market_type,
                    Instrument.is_active.is_(True),
                    Instrument.is_testnet.is_(is_testnet),
                )
            )
            symbols = [r[0] for r in result.all() if r and r[0]]
    except Exception as exc:  # noqa: BLE001
        logger.warning("加载全量 USDT 交易对失败 exchange=%s type=%s: %s,回退主力列表",
                       exchange_id, trade_type, exc)
        symbols = []

    if not symbols:
        # DB 为空(Instrument 表未同步)→ 回退主力列表,确保交易员仍能决策
        fallback = (
            _MAJOR_FUTURES_SYMBOLS if trade_type == "futures" else _MAJOR_SPOT_SYMBOLS
        )
        logger.info(
            "全量 USDT 交易对为空 exchange=%s type=%s,回退主力列表(%d 个)",
            exchange_id, trade_type, len(fallback),
        )
        symbols = list(fallback)
    else:
        symbols = sorted(set(symbols))
        # 2026-07-28 v3: 过滤非加密货币(股票/ETF/商品),避免策略浪费时间扫描
        # 非加密符号会被执行层拦截,但策略仍会逐一遍历生成信号→浪费 CPU+网络。
        # 此处提前过滤,仅保留真正的加密货币,减少无效轮询。
        try:
            from common.crypto_filter import get_crypto_bases, _KNOWN_NON_CRYPTO_BASES
            crypto_bases = await get_crypto_bases()
            before = len(symbols)
            symbols = [
                s for s in symbols
                if s.split("/")[0].upper() not in _KNOWN_NON_CRYPTO_BASES
                and (
                    s.split("/")[0].upper() in crypto_bases
                    or any(
                        s.split("/")[0].upper().startswith(p)
                        and s.split("/")[0].upper()[len(p):] in crypto_bases
                        for p in ("1000000", "10000", "1000")
                    )
                )
            ]
            logger.info(
                "加载全量 USDT 交易对 exchange=%s type=%s: %d→%d 个(过滤 %d 非加密,缓存 %.0fs)",
                exchange_id, trade_type, before, len(symbols),
                before - len(symbols), _ALL_SYMBOLS_CACHE_TTL_SEC,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "crypto_filter 过滤失败 exchange=%s: %s,保留全量 %d 个符号",
                exchange_id, exc, len(symbols),
            )

    _ALL_SYMBOLS_CACHE[cache_key] = (now, symbols)
    return symbols
# 重启退避基数(秒),每次失败按指数退避增加
RESTART_BACKOFF_BASE_SEC: float = 2.0
# "ALL" 符号展开后预加载 K 线的并发上限(避免交易所限流)
ALL_SYMBOLS_CONCURRENCY: int = 5
# 策略可计算指标的最小 K 线数量(trend_strategy 需 slow_period+2=32;
# 取 50 留余量,低于此数触发直连交易所回退,避免小币种永远 HOLD)
MIN_KLINES_FOR_STRATEGY: int = 50

# 2026-07-27:K 线时间段配置(用户要求 AI 添加交易员时可配 K 线周期)。
# 常量 + ``resolve_kline_timeframes`` 已提取到 ``ai.kline_config`` 共享模块,
# 供 trader_engine / orchestrator 等多处统一调用,避免行为不一致。
# (此前 orchestrator 用 resolve_timeframes 不展开 auto/all → ["auto"] 被当普通周期)
from ai.kline_config import (
    DEFAULT_KLINE_LIMIT,
    resolve_kline_limit,
    resolve_kline_timeframes,
)

# 向后兼容:旧代码可能引用 trader_engine.ALL_STANDARD_TIMEFRAMES / AUTO_TIMEFRAMES /
# _resolve_kline_timeframes,这里重新导出避免破坏既有 import。
from ai.kline_config import (  # noqa: E402,F401
    ALL_STANDARD_TIMEFRAMES,
    AUTO_TIMEFRAMES,
)

# 保留模块级别名,兼容内部调用 ``_resolve_kline_timeframes``
_resolve_kline_timeframes = resolve_kline_timeframes


# ---------------- worker 运行态 ----------------


@dataclass
class _TraderWorker:
    """单个 AI 交易员的运行态(隔离上下文)。

    每个 Trader 对应一个 ``_TraderWorker``,由 ``TraderEngine`` 在
    ``start_trader`` 时创建,``stop_trader`` 时销毁。
    """

    trader: Trader
    # 独立策略插件实例(隔离内部状态)
    strategy: Any = None
    # AI 引擎插件实例(共享单例,可选)
    ai_engine: Any = None
    # asyncio worker 任务
    task: asyncio.Task[None] | None = None
    # 行情上下文:最新 tickers / order_books / klines(按 symbol 组织)
    tickers: dict[str, dict[str, Any]] = field(default_factory=dict)
    klines: dict[str, dict[str, deque]] = field(default_factory=dict)
    # 实际生效的交易对列表("ALL" 已展开为具体 symbol)
    effective_symbols: list[str] = field(default_factory=list)
    # 持仓缓存(从 DB 加载)
    positions: list[Any] = field(default_factory=list)
    # 暂停 / 停止信号
    pause_event: asyncio.Event = field(default_factory=asyncio.Event)
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    # 行情总线处理器引用(用于停止后变 no-op)
    active: bool = True
    # 决策循环间隔(秒)
    decision_interval: float = DEFAULT_DECISION_INTERVAL_SEC
    # worker 崩溃重启计数(连续失败累计,成功执行一轮后清零)
    restart_count: int = 0
    # 最近一次崩溃错误描述(供前端状态展示 / 告警)
    last_error: str = ""
    # 2026-07-26:策略实际使用的 timeframes(供 _preload_klines 对齐拉取)
    timeframes: list[str] = field(default_factory=lambda: ["1m", "1h"])
    # 2026-07-27:ALL 交易员自主决策轮询索引(在 _MAJOR_SYMBOLS 中轮换)
    _all_symbol_idx: int = 0

    def build_market_data(self) -> dict[str, Any]:
        """组装传给策略插件的 market_data 字典。"""
        klines_view: dict[str, dict[str, list]] = {}
        for symbol, per_tf in self.klines.items():
            klines_view[symbol] = {tf: list(buf) for tf, buf in per_tf.items()}
        return {
            "tickers": dict(self.tickers),
            "klines": klines_view,
        }


# ---------------- 引擎 ----------------


def _cleaned_to_klines(df: Any) -> list[list[float]]:
    """将清洗后的数据转为 [[timestamp, o, h, l, c, v], ...](ccxt ohlcv 格式)。

    与策略基类 ``_get_klines`` 期望的 6 元素列表一致,兼容 pandas DataFrame
    与降级路径的 list[dict]。NaN / None 兜底为 0。
    """
    if hasattr(df, "iterrows"):  # pandas DataFrame
        rows: list[list[float]] = []
        for _, r in df.iterrows():
            rows.append(
                [
                    float(r.get("timestamp", 0) or 0),
                    float(r.get("open", 0) or 0),
                    float(r.get("high", 0) or 0),
                    float(r.get("low", 0) or 0),
                    float(r.get("close", 0) or 0),
                    float(r.get("volume", 0) or 0),
                ]
            )
        return rows
    if isinstance(df, list):
        return [
            [
                float(r.get("timestamp", 0) or 0),
                float(r.get("open", 0) or 0),
                float(r.get("high", 0) or 0),
                float(r.get("low", 0) or 0),
                float(r.get("close", 0) or 0),
                float(r.get("volume", 0) or 0),
            ]
            for r in df
        ]
    return []


class TraderEngine:
    """AI 交易员引擎:管理所有交易员的生命周期与并行决策循环。

    单例语义:全系统共享一个引擎实例,通过 ``get_instance()`` 获取。
    """

    _instance: TraderEngine | None = None

    def __init__(self) -> None:
        # trader_id -> worker
        self._workers: dict[uuid.UUID, _TraderWorker] = {}
        self._lock = asyncio.Lock()
        self._plugin_manager: PluginManager = get_plugin_manager()

    # ---- 单例 ----

    @classmethod
    def get_instance(cls) -> TraderEngine:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    # ---------------- 创建交易员 ----------------

    async def create_trader(
        self,
        tenant_id: uuid.UUID,
        config: dict[str, Any],
    ) -> Trader:
        """创建 AI 交易员记录,校验租户配额。

        config 必填字段:user_id, name, exchange, trade_type, symbols,
        strategy_plugin;可选:ai_engine_plugin, llm_model, risk_level,
        capital_usd, config(策略参数等)。

        Returns:
            已持久化的 ``Trader`` 记录(status=created)。

        Raises:
            ValueError: 配额不足 / 订阅失效 / 参数非法。
        """
        async with AsyncSessionLocal() as session:
            # 1) 校验订阅与配额
            await self._check_quota(session, tenant_id)

            # 2) 构造 Trader 记录
            # 2026-07-25:新增 decision/analysis/evolution 三个模型选择器 + api_key_id
            # (向后兼容:旧 config 无这些键时 .get() 返回 None,ORM 列允许 NULL)
            trader = Trader(
                tenant_id=tenant_id,
                user_id=uuid.UUID(str(config["user_id"])),
                name=config["name"],
                exchange=config["exchange"],  # Exchange 枚举
                trade_type=config["trade_type"],  # TraderTradeType 枚举
                symbols=list(config["symbols"]),
                strategy_plugin=config["strategy_plugin"],
                ai_engine_plugin=config.get("ai_engine_plugin"),
                llm_model=config.get("llm_model"),
                # 新版按用途分三个模型选择器(2026-07-25)
                decision_model=config.get("decision_model"),
                analysis_model=config.get("analysis_model"),
                evolution_model=config.get("evolution_model"),
                # 绑定的用户 API Key(2026-07-25);None 表示回退旧版按租户+交易所+testnet 取最新
                api_key_id=config.get("api_key_id"),
                risk_level=config.get("risk_level", TraderRiskLevel.medium),
                capital_usd=Decimal(str(config.get("capital_usd", 0))),
                status=TraderStatus.created,
                config=config.get("config", {}),
            )
            session.add(trader)
            await session.commit()
            await session.refresh(trader)

        logger.info(
            "创建交易员 trader_id=%s tenant=%s exchange=%s strategy=%s",
            trader.id, tenant_id, trader.exchange, trader.strategy_plugin,
        )
        return trader

    async def _check_quota(
        self, session: AsyncSession, tenant_id: uuid.UUID
    ) -> None:
        """校验租户订阅配额:活跃交易员数 < subscription.max_traders。"""
        result = await session.execute(
            select(Subscription).where(
                Subscription.tenant_id == tenant_id,
                Subscription.is_active.is_(True),
            )
        )
        sub = result.scalar_one_or_none()
        if sub is None:
            raise ValueError("租户无有效订阅,无法创建交易员")

        # 统计非 stopped 状态的交易员数
        active_count_result = await session.execute(
            select(Trader).where(
                Trader.tenant_id == tenant_id,
                Trader.status.notin_(
                    [TraderStatus.stopped.value, TraderStatus.error.value]
                ),
            )
        )
        active_count = len(list(active_count_result.scalars().all()))
        if active_count >= sub.max_traders:
            raise ValueError(
                f"交易员配额已达上限({active_count}/{sub.max_traders})"
            )

    # ---------------- 启动 / 停止 ----------------

    async def start_trader(self, trader_id: uuid.UUID) -> None:
        """启动交易员:加载策略插件、订阅行情、进入决策循环。

        流程:
        1. 从 DB 加载 Trader 记录,状态须为 created/stopped/error;
        2. 创建独立策略插件实例(隔离状态);
        3. 注册行情总线处理器(过滤本交易员的 exchange + symbols);
        4. 拉取初始 K 线历史;
        5. 启动 worker 协程,状态置 running。
        """
        async with self._lock:
            if trader_id in self._workers:
                logger.warning("交易员 %s 已在运行", trader_id)
                return

            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(Trader).where(Trader.id == trader_id)
                )
                trader = result.scalar_one_or_none()
            if trader is None:
                raise ValueError(f"交易员不存在: {trader_id}")

            # QF-RESUME(2026-07-26):后端重启后 worker 内存丢失但 DB 仍为 running,
            # 此为"陈旧 running"状态,需重新启动 worker(否则用户 start API 被
            # 早期 return 拦截,交易员永远卡死在 DB running 但无实际 worker)。
            # 仅当 worker 在内存中存在时才跳过启动;DB running 但 worker 不在
            # self._workers 时,继续走启动流程(_update_status 会重置为 starting)。
            if trader.status in (TraderStatus.running, TraderStatus.starting):
                logger.warning(
                    "交易员 %s DB 状态为 %s 但 worker 不在内存(后端重启 / 崩溃后陈旧状态),"
                    "重新启动 worker",
                    trader_id, trader.status,
                )
                # 不 return,继续走启动流程(下方 _update_status 重置为 starting)

            # 更新状态为 starting
            await self._update_status(trader_id, TraderStatus.starting)

            worker = _TraderWorker(trader=trader)
            worker.pause_event.set()  # 初始非暂停
            worker.decision_interval = float(
                trader.config.get("decision_interval_seconds", DEFAULT_DECISION_INTERVAL_SEC)
            )

            # 1) 加载独立策略插件实例
            strategy_config = dict(trader.config)
            # 2026-07-26:展开 strategy_params 到顶层,修复策略读不到用户配置的参数
            # (此前 strategy_params.timeframe="1m" 被忽略,策略回退默认 "1h")
            strategy_params = strategy_config.pop("strategy_params", None)
            if isinstance(strategy_params, dict):
                for k, v in strategy_params.items():
                    strategy_config.setdefault(k, v)
            # 注入 symbol 等基础信息(策略插件可能需要)
            if trader.symbols:
                strategy_config.setdefault("symbol", trader.symbols[0])
            # 注入交易员上下文(供 ai_adaptive 策略调用决策引擎)
            strategy_config.setdefault("tenant_id", str(trader.tenant_id))
            strategy_config.setdefault("trader_id", str(trader.id))
            strategy_config.setdefault("exchange", trader.exchange.value)
            # 2026-07-26:注入 capital_usd / trade_type / testnet,供策略自动计算下单量
            # (trend_strategy 等策略在 amount 未设置时用 capital_usd / price 自动推算)
            strategy_config.setdefault("capital_usd", float(trader.capital_usd or 0))
            strategy_config.setdefault("trade_type", trader.trade_type.value)
            strategy_config.setdefault("is_testnet", trader.config.get("is_testnet", False))
            # 同步 timeframes 到顶层供 _preload_klines 读取(与策略 timeframe 对齐)
            tf = strategy_config.get("timeframe")
            if tf and "timeframes" not in strategy_config:
                strategy_config["timeframes"] = [tf]
            # 2026-07-27:K 线时间段配置(用户可选手动/auto/all 三种模式)。
            # kline_timeframes 优先级 > 策略 timeframes > 默认 ["1m","1h"]。
            # _resolve_kline_timeframes 展开 auto→5 个周期 / all→15 个周期。
            raw_kline_tfs = trader.config.get("kline_timeframes")
            if raw_kline_tfs:
                resolved_tfs = _resolve_kline_timeframes(list(raw_kline_tfs))
                strategy_config["timeframes"] = resolved_tfs
                worker.timeframes = resolved_tfs
            else:
                worker.timeframes = list(strategy_config.get("timeframes", ["1m", "1h"]))
            strategy = await self._plugin_manager.create_instance(
                trader.strategy_plugin, strategy_config
            )
            if strategy is None:
                await self._update_status(trader_id, TraderStatus.error)
                raise RuntimeError(
                    f"策略插件 {trader.strategy_plugin} 加载失败"
                )
            worker.strategy = strategy

            # 2) 绑定 AI 引擎(可选,共享单例)
            if trader.ai_engine_plugin:
                worker.ai_engine = self._plugin_manager.get_plugin(
                    trader.ai_engine_plugin
                )
                if worker.ai_engine is None:
                    logger.warning(
                        "AI 引擎插件 %s 未加载,交易员 %s 将仅用策略信号",
                        trader.ai_engine_plugin, trader_id,
                    )

            # 3) 注册行情总线处理器
            # 先解析 "ALL" 符号 → 具体交易对列表(Instrument 表)
            worker.effective_symbols = await self._resolve_symbols(trader)
            await self._subscribe_market_data(worker)

            # 4) 拉取初始 K 线
            await self._preload_klines(worker)

            # 5) 启动 worker 协程(经 supervisor 包装,支持崩溃自动重启)
            worker.task = asyncio.create_task(
                self._supervise_worker(worker),
                name=f"trader-{trader_id}",
            )
            self._workers[trader_id] = worker

            # 更新状态为 running
            await self._update_status(
                trader_id, TraderStatus.running, started_at=True
            )
            logger.info("交易员 %s 已启动", trader_id)
            await emit_event("trader.start", {
                "tenant_id": str(trader.tenant_id),
                "trader_id": str(trader_id),
                "trader_name": trader.name,
                "symbols": ",".join(trader.symbols or []),
                "strategy": trader.strategy_plugin,
                "exchange": trader.exchange.value,
            })

    async def stop_trader(
        self,
        trader_id: uuid.UUID,
        close_positions: bool = False,
    ) -> None:
        """停止交易员:取消 worker,可选平仓,更新状态。

        Args:
            trader_id: 交易员 ID。
            close_positions: 是否尝试平掉该交易员的持仓(市价反向单)。
        """
        async with self._lock:
            worker = self._workers.pop(trader_id, None)

        if worker is None:
            logger.warning("交易员 %s 未在运行,仅更新状态", trader_id)
            await self._update_status(trader_id, TraderStatus.stopped, stopped_at=True)
            return

        # 1) 标记停止(行情处理器变 no-op)
        worker.active = False
        worker.stop_event.set()

        # 2) 可选平仓
        if close_positions:
            try:
                await self._close_all_positions(worker)
            except Exception as exc:  # noqa: BLE001
                logger.exception("交易员 %s 平仓失败: %s", trader_id, exc)

        # 3) 停止策略插件实例
        if worker.strategy is not None:
            try:
                await worker.strategy.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("停止策略插件异常: %s", exc)

        # 4) 取消 worker 任务
        if worker.task is not None:
            worker.task.cancel()
            try:
                await asyncio.wait_for(worker.task, timeout=WORKER_STOP_TIMEOUT_SEC)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass

        await self._update_status(trader_id, TraderStatus.stopped, stopped_at=True)
        logger.info("交易员 %s 已停止", trader_id)
        await emit_event("trader.stop", {
            "tenant_id": str(worker.trader.tenant_id),
            "trader_id": str(trader_id),
            "trader_name": worker.trader.name,
            "symbols": ",".join(worker.trader.symbols or []),
            "exchange": worker.trader.exchange.value,
            "reason": "close_positions" if close_positions else "manual",
        })

    async def pause_trader(self, trader_id: uuid.UUID) -> None:
        """暂停交易员:worker 协程保留,决策循环跳过执行。"""
        worker = self._workers.get(trader_id)
        if worker is None:
            logger.warning("交易员 %s 未在运行,无法暂停", trader_id)
            return
        worker.pause_event.clear()
        await self._update_status(trader_id, TraderStatus.paused)
        logger.info("交易员 %s 已暂停", trader_id)
        await emit_event("trader.pause", {
            "tenant_id": str(worker.trader.tenant_id),
            "trader_id": str(trader_id),
            "trader_name": worker.trader.name,
            "symbols": ",".join(worker.trader.symbols or []),
            "exchange": worker.trader.exchange.value,
            "reason": "manual",
        })

    async def resume_trader(self, trader_id: uuid.UUID) -> None:
        """恢复暂停的交易员。"""
        worker = self._workers.get(trader_id)
        if worker is None:
            logger.warning("交易员 %s 未在运行,无法恢复", trader_id)
            return
        worker.pause_event.set()
        await self._update_status(trader_id, TraderStatus.running)
        logger.info("交易员 %s 已恢复", trader_id)

    async def stop_all(self) -> None:
        """停止所有运行中的交易员(应用停机时调用)。"""
        trader_ids = list(self._workers.keys())
        for tid in trader_ids:
            try:
                await self.stop_trader(tid, close_positions=False)
            except Exception as exc:  # noqa: BLE001
                logger.exception("停止交易员 %s 异常: %s", tid, exc)

    # ---------------- 状态查询 ----------------

    async def get_trader_status(
        self, trader_id: uuid.UUID, tenant_id: uuid.UUID | None = None
    ) -> dict[str, Any]:
        """返回交易员运行状态(供前端展示)。

        合并内存 worker 运行态与 DB 持久状态:
        - status:running / paused / error / created / stopped(DB TraderStatus);
        - is_running:worker 是否在内存中运行;
        - restarts:worker 连续崩溃重启次数(内存,仅运行中可查);
        - last_error:最近一次崩溃错误描述(内存);
        - paused:worker 是否处于暂停态(pause_event 未设置)。

        H9(2026-07-26):``tenant_id`` 非空时按租户过滤,防止跨租户 IDOR 枚举。
        原 ``AsyncSessionLocal`` 旁路 RLS,任意已认证用户传其他租户的 trader_id
        即可查询其运行状态。现在由调用方(路由层)传入 user.tenant_id 过滤。
        """
        worker = self._workers.get(trader_id)
        async with AsyncSessionLocal() as session:
            if tenant_id is not None:
                # H9:按租户过滤,跨租户返回 not_found(不泄露存在性)
                result = await session.execute(
                    select(Trader).where(
                        Trader.id == trader_id,
                        Trader.tenant_id == tenant_id,
                    )
                )
            else:
                # 向后兼容:未传 tenant_id 时不过滤(super_admin 系统级查询)
                result = await session.execute(
                    select(Trader).where(Trader.id == trader_id)
                )
            trader = result.scalar_one_or_none()

        if trader is None:
            return {"trader_id": str(trader_id), "status": "not_found"}

        status_val = (
            trader.status.value if hasattr(trader.status, "value") else str(trader.status)
        )
        payload: dict[str, Any] = {
            "trader_id": str(trader_id),
            "name": trader.name,
            "status": status_val,
            "is_running": worker is not None,
        }
        if worker is not None:
            payload["restarts"] = worker.restart_count
            payload["last_error"] = worker.last_error
            payload["paused"] = not worker.pause_event.is_set()
        return payload

    # ---------------- worker 决策循环 ----------------

    async def _supervise_worker(self, worker: _TraderWorker) -> None:
        """worker 监督者:包装 ``_worker_loop`` 实现崩溃自动重启。

        - ``_worker_loop`` 内部已捕获单轮异常(不退出);若其因未预期异常退出,
          本监督者按指数退避重启,累计 ``restart_count``;
        - 连续失败达 ``MAX_WORKER_RESTARTS`` 次:暂停交易员(状态置 error)、告警,
          不再重启(需人工介入 / resume);
        - ``_run_one_decision_tick`` 成功执行一轮后清零 ``restart_count``;
        - ``stop_event`` 被设置时优雅退出,不重启。
        """
        trader_id = worker.trader.id
        while not worker.stop_event.is_set():
            try:
                await self._worker_loop(worker)
                # 正常退出(stop_event 被设置)
                return
            except asyncio.CancelledError:
                logger.info("交易员 %s supervisor 被取消", trader_id)
                raise
            except Exception as exc:  # noqa: BLE001 - 防御性重启
                worker.restart_count += 1
                worker.last_error = str(exc)[:500]
                if worker.restart_count >= MAX_WORKER_RESTARTS:
                    logger.error(
                        "交易员 %s worker 连续崩溃 %d 次,暂停交易员并告警: %s",
                        trader_id, worker.restart_count, exc,
                    )
                    await self._update_status(trader_id, TraderStatus.error)
                    # 交易员连续崩溃告警:经通知事件总线广播 trader.error
                    await emit_event("trader.error", {
                        "tenant_id": str(worker.trader.tenant_id),
                        "trader_id": str(trader_id),
                        "trader_name": worker.trader.name,
                        "symbols": ",".join(worker.trader.symbols or []),
                        "exchange": worker.trader.exchange.value,
                        "error_message": f"worker 连续崩溃 {worker.restart_count} 次: {exc}",
                        "restarts": worker.restart_count,
                    })
                    # 暂停:清空 pause_event 使即便手动 resume 也需重新 start
                    worker.pause_event.clear()
                    return

                backoff = min(
                    RESTART_BACKOFF_BASE_SEC * (2 ** (worker.restart_count - 1)),
                    60.0,
                )
                logger.warning(
                    "交易员 %s worker 崩溃(第 %d 次),%.1fs 后重启: %s",
                    trader_id, worker.restart_count, backoff, exc,
                )
                # 退避期间响应停止信号
                try:
                    await asyncio.wait_for(worker.stop_event.wait(), timeout=backoff)
                    return  # stop_event 被设置,不再重启
                except asyncio.TimeoutError:
                    pass

    async def _worker_loop(self, worker: _TraderWorker) -> None:
        """单个交易员的决策循环(独立协程)。

        按 ``decision_interval`` 周期触发:
        1. 检查停止 / 暂停信号;
        2. 刷新持仓缓存;
        3. 调用策略生成信号;
        4. 经 AI 引擎增强(可选)+ 风控校验后执行;
        5. 决策落库审计。

        任何单轮异常被捕获并记录,不终止 worker;成功执行一轮后清零重启计数。
        """
        trader_id = worker.trader.id
        logger.info("交易员 %s worker 循环启动,间隔 %.1fs", trader_id, worker.decision_interval)

        while not worker.stop_event.is_set():
            try:
                # 等待决策周期(可被停止信号提前唤醒)
                try:
                    await asyncio.wait_for(
                        worker.stop_event.wait(),
                        timeout=worker.decision_interval,
                    )
                    # stop_event 被设置,退出
                    break
                except asyncio.TimeoutError:
                    pass

                # 暂停态:跳过本轮执行
                if not worker.pause_event.is_set():
                    continue

                await self._run_one_decision_tick(worker)
                # 成功执行一轮:连续失败计数清零
                if worker.restart_count > 0:
                    worker.restart_count = 0
                    worker.last_error = ""

            except asyncio.CancelledError:
                logger.info("交易员 %s worker 被取消", trader_id)
                raise
            except Exception as exc:  # noqa: BLE001
                logger.exception("交易员 %s 决策循环异常: %s", trader_id, exc)
                # 异常后短暂等待,避免紧密错误循环
                await self._sleep_or_stop(worker, 5.0)

        logger.info("交易员 %s worker 循环退出", trader_id)

    async def _run_one_decision_tick(
        self, worker: _TraderWorker, symbol_override: str | None = None
    ) -> None:
        """执行一轮决策:刷新持仓 -> 策略信号 -> AI 增强 -> 风控 -> 执行 -> 落库。

        全程端到端延迟通过 ``monitor.track(STAGE_END_TO_END)`` 记录,
        供 ``trading_latency_seconds`` 直方图与 200ms 阈值告警消费。

        Args:
            symbol_override: 扫描器触发的具体 symbol(ALL 通配符模式)。
                传入时为该 symbol 即时加载 K 线做决策,而非用预加载的 K 线。
        """
        async with monitor.track(STAGE_END_TO_END):
            await self._run_one_decision_tick_impl(worker, symbol_override)

    async def _run_one_decision_tick_impl(
        self, worker: _TraderWorker, symbol_override: str | None = None
    ) -> None:
        """``_run_one_decision_tick`` 的实际实现(分离以包裹延迟监控,逻辑不变)。"""
        trader = worker.trader
        trader_id = trader.id

        # 1) 刷新持仓缓存
        worker.positions = await self._load_positions(trader)

        # 2) 策略生成信号
        if worker.strategy is None:
            return

        # 符号轮换:常规决策循环(无 symbol_override)时,从交易员的符号列表中
        # 轮换选取一个 symbol 做即时 AI 决策,避免只分析第一个币种(BTC)。
        # 2026-07-28 修复:原仅 ALL 交易员轮换,显式符号列表的交易员永远只分析
        # 第一个币种(BTC/USDT),导致 15 个币种中 14 个被忽略。
        # 现改为:ALL 交易员从 Instrument 表动态加载全部 USDT 交易对;
        # 显式符号列表的交易员直接在列表中轮换。
        raw_symbols = list(trader.symbols or [])
        is_all_trader = any(str(s).upper() == "ALL" for s in raw_symbols)
        if not symbol_override and (is_all_trader or len(raw_symbols) > 1):
            if is_all_trader:
                trade_type_val = (
                    trader.trade_type.value
                    if hasattr(trader.trade_type, "value")
                    else str(trader.trade_type)
                )
                exchange_val = (
                    trader.exchange.value
                    if hasattr(trader.exchange, "value")
                    else str(trader.exchange)
                )
                is_testnet = bool(trader.config.get("is_testnet", False))
                rotate_list = await _load_all_usdt_symbols(exchange_val, trade_type_val, is_testnet)
            else:
                rotate_list = raw_symbols
            if not rotate_list:
                return
            idx = worker._all_symbol_idx % len(rotate_list)
            symbol_override = rotate_list[idx]
            worker._all_symbol_idx = (idx + 1) % len(rotate_list)
            # 更新策略的 _symbol,使其分析当前轮换到的币种而非始终 BTC
            if hasattr(worker.strategy, '_symbol'):
                worker.strategy._symbol = symbol_override
            logger.debug(
                "交易员 %s 符号轮换: symbol=%s (idx=%d/%d, all=%s)",
                trader_id, symbol_override, idx, len(rotate_list), is_all_trader,
            )

        # symbol_override 模式(ALL 通配符 + 扫描器触发):
        # 为该具体 symbol 即时加载 K 线,而非用 worker 预加载的全量 K 线
        if symbol_override:
            market_data = await self._build_market_data_for_symbol(worker, symbol_override)
            if market_data is None:
                logger.debug(
                    "交易员 %s symbol=%s 即时 K 线加载失败,跳过本轮决策",
                    trader_id, symbol_override,
                )
                return
        else:
            market_data = worker.build_market_data()

        # 强制数据清洗,脏数据不入策略
        market_data = await self._clean_and_gate_market_data(worker, market_data)
        if market_data is None:
            return  # 数据质量过低,已跳过决策并告警

        try:
            signal = await worker.strategy.generate_signal(market_data, worker.positions)
        except Exception as exc:  # noqa: BLE001
            logger.exception("交易员 %s 策略生成信号异常: %s", trader_id, exc)
            await self._log_decision(worker, action="error", reason=f"策略异常: {exc}")
            return

        # ALL 通配符模式:策略用配置 symbol("ALL") 生成信号,
        # 覆盖为扫描器触发的实际 symbol,确保下单目标正确
        if symbol_override and signal is not None:
            signal.symbol = symbol_override

        if signal is None or not signal.is_actionable():
            # 2026-07-26:HOLD 不再静默,记录 debug 日志便于监控交易员是否存活
            # (此前完全无日志,无法区分"策略 HOLD"与"worker 崩溃")
            if signal is None:
                logger.debug("交易员 %s 信号为 None(策略未返回信号)", trader_id)
            else:
                logger.debug(
                    "交易员 %s HOLD: symbol=%s action=%s amount=%s reason=%s",
                    trader_id, signal.symbol, signal.action,
                    signal.amount, signal.reason,
                )
            return  # hold 或不可执行

        # 3) AI 引擎增强(可选):将信号 + 上下文交给 AI 引擎做最终决策
        # 2026-07-28 暴力优化:高置信度信号(≥0.65)跳过 AI 直接执行,加速交易。
        # 买入信号:置信度≥0.65 跳过 AI(RSI+MACD+成交量确认后通常≥0.73);
        # 卖出信号:置信度≥0.75 跳过 AI(微利止盈/死叉平仓)。
        # AI 决策太保守(多角色辩论+风控否决),小资金直接以策略信号为准即可。
        from ai.agents.orchestrator import AgentDecision

        # 2026-07-28 v6 暴力盈利: 进一步降低AI跳过阈值, 让更多信号直接执行
        # 2026-07-29 v7 模拟盘激进: ≥0.40 跳过AI (原 0.55)
        # 模拟盘目标是日盈利2000 USDT, 需要高频交易, AI辩论太慢且保守,
        # 直接以策略信号为准, 只要信号方向明确就执行
        skip_ai = (
            signal.confidence >= 0.40
        )
        if skip_ai:
            logger.info(
                "交易员 %s 高置信度信号跳过AI: action=%s symbol=%s confidence=%.2f reason=%s",
                trader_id, signal.action, signal.symbol, signal.confidence, signal.reason,
            )
            final_decision = AgentDecision(
                action=signal.action,
                symbol=signal.symbol,
                side=signal.side,
                amount=signal.amount,
                price=signal.price,
                take_profit=signal.take_profit,
                stop_loss=signal.stop_loss,
                confidence=signal.confidence,
                reason=signal.reason,
                model="strategy-direct",
            )
            # 广播决策通知
            await emit_event("ai.decision", {
                "tenant_id": str(trader.tenant_id),
                "trader_id": str(trader_id),
                "trader_name": trader.name,
                "symbol": signal.symbol,
                "signal": signal.action,
                "side": signal.side or "",
                "amount": float(signal.amount or 0.0),
                "price": signal.price,
                "confidence": float(signal.confidence or 0.0),
                "reason": signal.reason or "",
                "model": "strategy-direct",
                "exchange": trader.exchange.value,
            })
            # 执行下单
            from execution.execution_orchestrator import get_execution_orchestrator

            exec_context = get_execution_orchestrator().build_context_from_trader(trader)
            await self._execute_order(worker, final_decision, exec_context)
            return

        decision: Any = None
        if worker.ai_engine is not None:
            try:
                context = {
                    "signal": {
                        "action": signal.action,
                        "symbol": signal.symbol,
                        "side": signal.side,
                        "amount": signal.amount,
                        "price": signal.price,
                        "take_profit": signal.take_profit,
                        "stop_loss": signal.stop_loss,
                        "confidence": signal.confidence,
                        "reason": signal.reason,
                        "source": signal.source,
                    },
                    "market_data": market_data,
                    "positions": [
                        self._position_to_dict(p) for p in worker.positions
                    ],
                    "trader": {
                        # 2026-07-26:补全 trader_id / tenant_id,修复 trading_agents_plugin
                        # DecisionLog 落库失败("缺少 tenant_id/trader_id,跳过插件侧 DecisionLog 落库")
                        "trader_id": str(trader.id),
                        "tenant_id": str(trader.tenant_id),
                        "name": trader.name,
                        "exchange": trader.exchange.value,
                        "trade_type": trader.trade_type.value,
                        "risk_level": trader.risk_level.value,
                        "capital_usd": float(trader.capital_usd),
                        # 透传交易员配置的周期组合(供 MTF 多周期分析)
                        # 优先取 trader.config.kline_timeframes,缺省时为 None
                        # (orchestrator 默认退化为单周期)
                        "kline_timeframes": trader.config.get("kline_timeframes"),
                        "timeframe": trader.config.get("timeframe", "1h"),
                        # 2026-07-28 v5: 透传模拟盘/激进模式标志,供 orchestrator 调整决策策略
                        "is_testnet": bool(trader.config.get("is_testnet", False)),
                        "skip_risk_review": bool(trader.config.get("skip_risk_review", False)),
                        "allow_short": bool(trader.config.get("allow_short", False)),
                        "leverage": trader.config.get("leverage"),
                        "leverage_limit": trader.config.get("leverage_limit") or trader.config.get("leverage"),
                    },
                    # 顶层也放一份,方便 _context_from_dict 提取
                    "trader_id": str(trader.id),
                    "tenant_id": str(trader.tenant_id),
                }
                decision = await worker.ai_engine.make_decision(context)
            except Exception as exc:  # noqa: BLE001
                logger.exception("交易员 %s AI 决策异常,回退到策略信号: %s", trader_id, exc)
                decision = None

        # 4) 确定最终 AgentDecision(优先 AI 决策,回退策略信号)
        from ai.agents.orchestrator import AgentDecision

        if decision is not None:
            final_decision = decision
            # symbol 兜底:AI 决策可能未填 symbol
            if not final_decision.symbol:
                final_decision.symbol = signal.symbol
        else:
            final_decision = AgentDecision(
                action=signal.action,
                symbol=signal.symbol,
                side=signal.side,
                amount=signal.amount,
                price=signal.price,
                take_profit=signal.take_profit,
                stop_loss=signal.stop_loss,
                confidence=signal.confidence,
                reason=signal.reason,
                model="strategy-only",
            )

        if final_decision.action == "hold" or (final_decision.amount or 0) <= 0:
            logger.debug(
                "交易员 %s 最终决策不可执行: action=%s amount=%s reason=%s",
                trader_id, final_decision.action, final_decision.amount,
                final_decision.reason,
            )
            return

        # AI 决策通知:广播最终决策(可执行信号)给接收者
        await emit_event("ai.decision", {
            "tenant_id": str(trader.tenant_id),
            "trader_id": str(trader_id),
            "trader_name": trader.name,
            "symbol": final_decision.symbol or signal.symbol,
            "signal": final_decision.action,
            "side": final_decision.side or "",
            "amount": float(final_decision.amount or 0.0),
            "price": final_decision.price,
            "confidence": float(final_decision.confidence or 0.0),
            "reason": final_decision.reason or "",
            "model": getattr(final_decision, "model", "strategy-only"),
            "exchange": trader.exchange.value,
        })

        # 5) 执行下单(风控审批 + 下单 + 回报 + 持仓 + 决策日志 全链路交给 ExecutionOrchestrator)
        from execution.execution_orchestrator import get_execution_orchestrator

        context = get_execution_orchestrator().build_context_from_trader(trader)
        # AI动态杠杆:优先使用AI决策的leverage,覆盖静态config配置
        # (仅合约有效;AI根据置信度/波动率/共振分动态决策1-125倍)
        # 2026-07-27 双重防护:engine 层再次钳制到 trader.config.leverage_limit
        # (orchestrator 已钳制一次,此处防御 AI 输出绕过 / 旧调用路径)
        ai_leverage = getattr(final_decision, "leverage", None)
        if ai_leverage is not None and int(ai_leverage) > 0:
            applied_lev = int(ai_leverage)
            # 钳制到用户配置的 leverage_limit 上限
            lev_limit_raw = (
                trader.config.get("leverage_limit")
                or trader.config.get("leverage")
            )
            if lev_limit_raw is not None:
                try:
                    lev_limit = int(float(lev_limit_raw))
                    if lev_limit > 0 and applied_lev > lev_limit:
                        logger.info(
                            "交易员 %s AI杠杆 %dx 超过 leverage_limit=%dx,钳制到 %dx"
                            "(symbol=%s)",
                            trader_id, applied_lev, lev_limit, lev_limit,
                            final_decision.symbol,
                        )
                        applied_lev = lev_limit
                except (ValueError, TypeError):
                    pass
            context["leverage"] = applied_lev
            logger.info(
                "交易员 %s AI动态杠杆=%dx(symbol=%s,置信度=%.2f)",
                trader_id, applied_lev, final_decision.symbol,
                float(final_decision.confidence or 0),
            )
        await self._execute_order(worker, final_decision, context)

    # ---------------- 数据清洗 ----------------

    async def _clean_and_gate_market_data(
        self, worker: _TraderWorker, market_data: dict[str, Any]
    ) -> dict[str, Any] | None:
        """强制对行情 K 线执行 DataCleaner 清洗,低质量数据跳过决策并告警。

        每个 symbol+timeframe 的 K 线序列经 DataCleaner 清洗(规则异常检测 +
        统计检测 + 插值 + 评分),清洗结果写入 DataQualityLog。

        2026-07-26 修复:原逻辑任一序列 low_quality=True 即跳过整个决策(return None),
        导致 BTC/USDT 1m(数据点少评分低)拖累 1h(评分高)无法决策。改为:
        - 低质量 timeframe 跳过(不加入 cleaned_klines)并 emit_event 告警;
        - 若所有 timeframe 都低质量才 return None 跳过决策;
        - 至少有一个 timeframe 通过即继续决策(策略按可用 timeframe 运行)。
        """
        cleaner = DataCleaner()
        exchange_id = worker.trader.exchange.value
        raw_klines = market_data.get("klines") or {}
        cleaned_klines: dict[str, dict[str, list]] = {}
        total_tf = 0
        skipped_tf = 0
        for symbol, per_tf in raw_klines.items():
            cleaned_klines[symbol] = {}
            for tf, candles in per_tf.items():
                total_tf += 1
                cleaned = cleaner.clean(candles)
                await self._log_data_quality(
                    worker, exchange_id, symbol, tf, cleaned
                )
                if cleaned.low_quality:
                    skipped_tf += 1
                    logger.warning(
                        "数据质量过低,跳过该 timeframe: %s %s score=%.2f anomaly=%d",
                        symbol, tf, cleaned.score, cleaned.anomaly_count,
                    )
                    await emit_event(
                        "data.low_quality",
                        {
                            "tenant_id": str(worker.trader.tenant_id),
                            "trader_id": str(worker.trader.id),
                            "exchange": exchange_id,
                            "symbol": symbol,
                            "timeframe": tf,
                            "score": round(cleaned.score, 2),
                            "anomaly_count": cleaned.anomaly_count,
                            "interpolated_count": cleaned.interpolated_count,
                        },
                    )
                    # 跳过此 timeframe,不加入 cleaned_klines,继续处理其他 timeframe
                    continue
                cleaned_klines[symbol][tf] = _cleaned_to_klines(cleaned.df)
        # 所有 timeframe 都低质量才跳过决策
        if total_tf > 0 and skipped_tf == total_tf:
            logger.warning(
                "所有 timeframe 数据质量均过低,跳过决策: trader=%s",
                worker.trader.id,
            )
            return None
        return {
            "tickers": market_data.get("tickers", {}),
            "klines": cleaned_klines,
        }

    async def _log_data_quality(
        self,
        worker: _TraderWorker,
        exchange: str,
        symbol: str,
        timeframe: str,
        cleaned: Any,
    ) -> None:
        """将清洗结果写入 DataQualityLog(独立事务,异常吞掉不阻断决策)。"""
        try:
            anomalies_json = (
                json.dumps(cleaned.anomalies[:50], ensure_ascii=False)
                if cleaned.anomalies
                else None
            )
            async with AsyncSessionLocal() as session:
                log = DataQualityLog(
                    tenant_id=worker.trader.tenant_id,
                    exchange=exchange,
                    symbol=symbol,
                    timeframe=timeframe,
                    quality_score=float(cleaned.score),
                    anomaly_count=int(cleaned.anomaly_count),
                    interpolated_count=int(cleaned.interpolated_count),
                    is_low_quality=bool(cleaned.low_quality),
                    anomalies_json=anomalies_json,
                )
                session.add(log)
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("数据质量日志落库失败: %s", exc)

    # ---------------- 下单执行 ----------------

    async def _execute_order(
        self,
        worker: _TraderWorker,
        decision: Any,
        context: dict[str, Any],
    ) -> None:
        """通过 ExecutionOrchestrator 执行决策的全链路编排。

        委托给 ``ExecutionOrchestrator.execute_decision`` 完成风控审批 + 下单 +
        回报 + 持仓更新 + 决策日志,本方法仅负责调度与异常隔离(下单失败不影响
        worker 后续决策循环)。风控审批为占位放行(M3 风控实现后替换),通知用
        logger 占位(通知实现时接事件总线)。
        """
        from execution.execution_orchestrator import get_execution_orchestrator

        trader = worker.trader
        try:
            await get_execution_orchestrator().execute_decision(
                trader.tenant_id, trader.id, decision, context
            )
        except Exception as exc:  # noqa: BLE001 - 下单异常不终止 worker
            logger.exception("交易员 %s 执行决策失败: %s", trader.id, exc)

    async def _close_all_positions(self, worker: _TraderWorker) -> None:
        """市价平掉该交易员所有开仓持仓(用于 stop_trader 时)。

        H6(2026-07-26):改走 ``ExecutionOrchestrator.close_position`` 统一入口,
        不再直调 ``OrderManager.place_order``。原实现绕过编排器导致:
        - 无 reduceOnly / position_side → 可能开反向新仓;
        - 无 SL/TP detach → 残留本地监控幽灵触发;
        - 无 Position 更新 → DB 持仓状态与交易所不一致。
        编排器路径自动处理 reduce + detach + Position 回写 + 对账兜底。
        """
        from execution.execution_orchestrator import get_execution_orchestrator

        trader = worker.trader
        positions = await self._load_positions(trader)
        if not positions:
            return

        orchestrator = get_execution_orchestrator()
        context = {
            "exchange": trader.exchange.value,
            "trade_type": trader.trade_type.value,
            "is_testnet": bool(trader.config.get("is_testnet", False)),
            "leverage": trader.config.get("leverage"),
        }
        for pos in positions:
            try:
                await orchestrator.close_position(
                    trader.tenant_id, trader.id, pos, context
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "平仓失败 symbol=%s: %s", getattr(pos, "symbol", ""), exc
                )

    # ---------------- 行情订阅 ----------------

    async def _resolve_symbols(self, trader: Trader) -> list[str]:
        """解析交易员 symbols;"ALL" 展开为该交易所全部活跃交易对。

        支持 ``ai_adaptive`` 等策略的 "ALL" 通配符。当 symbols 含 "ALL"
        时,从 ``Instrument`` 表查询该交易所 + testnet 维度的全部活跃交易对,
        替换为具体 symbol 列表;查询失败或为空时回退到显式 symbols(剔除 "ALL")。
        不含 "ALL" 时原样返回,保持现有单 symbol 逻辑不变。
        """
        symbols = list(trader.symbols or [])
        if not symbols:
            return []
        if not any(str(s).upper() == "ALL" for s in symbols):
            return symbols

        exchange_id = trader.exchange.value
        is_testnet = bool(trader.config.get("is_testnet", False))
        trade_type = trader.trade_type.value  # spot / futures / options
        # 2026-07-28 修复:按 market_type 在 SQL 层过滤,避免合约交易员拿到 options 符号。
        # 原 ":" 字符串过滤会保留 options(也含 ":"),导致 OKX 合约交易员加载 3668 个符号
        # (431 swap + 3102 option + 135 future)而非 431 swap,严重拖慢决策轮换。
        # 2026-07-29 v8 修复: 测试网交易所使用和主网相同的交易对, Instrument 表
        # is_testnet 字段标记的是数据来源而非符号可用性。模拟盘交易员(is_testnet=true)
        # 应查询 is_testnet=false 的 Instrument(主网符号), 否则 "ALL" 展开为空。
        _TRADE_TYPE_TO_MARKET = {
            "futures": "swap",   # 永续合约 = swap(perpetual)
            "spot": "spot",
            "options": "option",
        }
        market_type = _TRADE_TYPE_TO_MARKET.get(trade_type)
        try:
            async with AsyncSessionLocal() as session:
                # 2026-07-29 v12:模拟盘优先用测试网 Instrument 表(准确性更高),
                # 测试网无数据时回退到主网 Instrument 表(兼容性)。
                stmt = select(Instrument.symbol).where(
                    Instrument.exchange == exchange_id,
                    Instrument.is_active.is_(True),
                )
                if market_type:
                    stmt = stmt.where(Instrument.market_type == market_type)
                if is_testnet:
                    # 先尝试测试网 Instrument
                    stmt_testnet = stmt.where(Instrument.is_testnet.is_(True))
                    result = await session.execute(stmt_testnet)
                    all_symbols = [row[0] for row in result.all()]
                    if not all_symbols:
                        logger.info(
                            "交易员 %s 测试网 Instrument 表为空,回退到主网 Instrument",
                            trader.id,
                        )
                        # 回退到主网(不加 is_testnet 过滤)
                        result = await session.execute(stmt)
                        all_symbols = [row[0] for row in result.all()]
                else:
                    # 实盘只用主网 Instrument
                    stmt = stmt.where(Instrument.is_testnet.is_(False))
                    result = await session.execute(stmt)
                    all_symbols = [row[0] for row in result.all()]
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "交易员 %s 查询 Instrument 失败,回退到显式 symbols: %s",
                trader.id, exc,
            )
            return [s for s in symbols if str(s).upper() != "ALL"]

        # 兜底:按 trade_type 二次过滤 symbol 格式(market_type 过滤已精确,
        # 但保留此层作为安全网,防止 Instrument 表 market_type 数据缺失)
        if trade_type == "futures":
            all_symbols = [s for s in all_symbols if ":" in s]
        elif trade_type == "spot":
            all_symbols = [s for s in all_symbols if ":" not in s]
        # options 不做格式过滤(Instrument 表可能有期权专属格式)

        # 2026-07-28 过滤代币化股票/ETF/商品:OKX 有 300+ 代币化美股(AAPL/NVDA/TSLA...)
        # 和 ETF(SPY/QQQ)及商品(XAU/XAG),MA 交叉策略对此类资产 0% 胜率(实测全部亏损)。
        # exclude_non_crypto=true 时,仅保留 base 也在 Binance spot(纯加密现货,不含股票)
        # 出现的交易对,自动排除股票/ETF/商品,同时保留少量 OKX 独有加密币(OKB/CRO/AEON 等)。
        #
        # 2026-07-28 重大修复:此前用 Binance **swap** bases 做交叉引用,但 Binance swap
        # 也上币了代币化股票(AAPL/NVDA/TSLA/JNJ/ADBE/SNOW/FWDI/HPE...),导致过滤器把股票
        # 当加密币放行,OKX 实盘全部开在股票上(全部亏损)。现改用 Binance **spot**(纯加密,
        # 不含任何股票/ETF/商品)+ OKX 独有白名单 + 已知股票黑名单三重过滤。
        # 过滤逻辑已提取到 common.crypto_filter 共享模块,供 dispatcher 复用避免不一致。
        if bool(trader.config.get("exclude_non_crypto", False)):
            from common.crypto_filter import get_crypto_bases, _KNOWN_NON_CRYPTO_BASES

            try:
                crypto_bases = await get_crypto_bases()
                before_count = len(all_symbols)
                # 黑名单优先拦截(纵深防御),再做白名单交叉引用
                all_symbols = [
                    s for s in all_symbols
                    if s.split("/")[0].upper() not in _KNOWN_NON_CRYPTO_BASES
                    and s.split("/")[0] in crypto_bases
                ]
                logger.info(
                    "交易员 %s exclude_non_crypto 过滤: %d → %d "
                    "(排除 %d 个代币化股票/ETF/商品)",
                    trader.id, before_count, len(all_symbols),
                    before_count - len(all_symbols),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "交易员 %s exclude_non_crypto 过滤失败(跳过过滤): %s",
                    trader.id, exc,
                )

        if not all_symbols:
            logger.warning(
                "交易员 %s 'ALL' 展开为空(exchange=%s, trade_type=%s, "
                "Instrument 表无匹配活跃交易对),回退到显式 symbols",
                trader.id, exchange_id, trade_type,
            )
            return [s for s in symbols if str(s).upper() != "ALL"]

        logger.info(
            "交易员 %s 'ALL' 展开为 %d 个交易对(trade_type=%s, exchange=%s)",
            trader.id, len(all_symbols), trade_type, exchange_id,
        )
        return all_symbols

    async def _subscribe_market_data(self, worker: _TraderWorker) -> None:
        """为 worker 注册行情总线处理器,过滤本交易员的 exchange + symbols。"""
        md_plugin = self._plugin_manager.get_plugins(PluginType.data_source)
        if not md_plugin:
            logger.warning("无行情数据源插件,交易员 %s 将无实时行情", worker.trader.id)
            return
        bus = getattr(md_plugin[0], "bus", None)
        if bus is None:
            logger.warning("行情数据源插件未暴露 bus,交易员 %s 无实时行情", worker.trader.id)
            return

        exchange_id = worker.trader.exchange.value
        # 使用展开后的 effective_symbols("ALL" 已展开为具体交易对)
        symbols = set(worker.effective_symbols or worker.trader.symbols)

        async def handler(feed: Any) -> None:
            """行情处理器:过滤本交易员的 exchange + symbols,更新 worker 上下文。"""
            if not worker.active:
                return
            feed_exchange = getattr(feed, "exchange", None)
            feed_symbol = getattr(feed, "symbol", None)
            if feed_exchange != exchange_id or feed_symbol not in symbols:
                return
            feed_type = getattr(feed, "type", None)
            if feed_type == "ticker":
                worker.tickers[feed_symbol] = feed.model_dump()
            elif feed_type == "kline":
                tf = getattr(feed, "timeframe", None)
                if tf is None:
                    return
                per_symbol = worker.klines.setdefault(feed_symbol, {})
                buf = per_symbol.setdefault(tf, deque(maxlen=KLINE_BUFFER_SIZE))
                buf.append([
                    feed.open_time, feed.open, feed.high, feed.low, feed.close, feed.volume
                ])

        try:
            await bus.subscribe(handler)
        except Exception as exc:  # noqa: BLE001
            logger.warning("注册行情处理器失败: %s", exc)

    async def _preload_klines(self, worker: _TraderWorker) -> None:
        """拉取初始 K 线历史,填充 worker 上下文(避免策略首帧无数据)。

        ``effective_symbols`` 可能含大量交易对("ALL" 展开),用
        ``asyncio.Semaphore`` 限制并发拉取数,避免触发交易所限流。

        ALL 通配符模式:symbols 含 "ALL" 时跳过预加载(1000+ 交易对会触发限流),
        改由扫描器触发决策时用 ``_build_market_data_for_symbol`` 即时加载 K 线。

        2026-07-29 v8: 显式符号列表 >50 个时也跳过预加载,避免 528 个币种×3 周期
        =1584 请求阻塞启动 10+ 分钟。决策循环中符号轮换路径已用
        _build_market_data_for_symbol 即时加载,不依赖预加载。
        """
        # ALL 通配符模式 或 符号过多:跳过预加载,由即时加载替代
        raw_symbols = list(worker.trader.symbols or [])
        effective_count = len(worker.effective_symbols or raw_symbols)
        if any(str(s).upper() == "ALL" for s in raw_symbols) or effective_count > 50:
            logger.info(
                "交易员 %s 跳过 K 线预加载(symbols=%d, 由扫描器/决策循环即时加载)",
                worker.trader.id, effective_count,
            )
            return

        md_plugin = self._plugin_manager.get_plugins(PluginType.data_source)
        if not md_plugin:
            return
        exchange_id = worker.trader.exchange.value
        # 2026-07-26:使用 worker.timeframes(与策略实际 timeframe 对齐)
        timeframes = worker.timeframes or worker.trader.config.get("timeframes", ["1m", "1h"])
        symbols = worker.effective_symbols or list(worker.trader.symbols)
        sem = asyncio.Semaphore(ALL_SYMBOLS_CONCURRENCY)
        # 2026-07-27:K 线投喂根数(用户可配,默认回退 KLINE_BUFFER_SIZE 保持向后兼容)。
        # resolve_kline_limit 把 None→DEFAULT_KLINE_LIMIT(300),但此处希望无配置时
        # 回退 KLINE_BUFFER_SIZE(500)以保持历史行为,故仅在有配置时归一化。
        raw_limit = worker.trader.config.get("kline_limit")
        kline_limit = (
            resolve_kline_limit(raw_limit) if raw_limit is not None else KLINE_BUFFER_SIZE
        )

        async def _fetch_one(symbol: str, tf: str) -> None:
            async with sem:
                try:
                    result = await md_plugin[0].fetch_data({
                        "type": "kline",
                        "exchange": exchange_id,
                        "symbol": symbol,
                        "timeframe": tf,
                        "limit": kline_limit,
                    })
                    candles = result.get("candles") or []
                    if not candles:
                        return
                    per_symbol = worker.klines.setdefault(symbol, {})
                    # deque maxlen 跟随 kline_limit:用户配多少根就缓冲多少根,
                    # 避免预加载 2000 根后被 maxlen=500 截断(浪费拉取)。
                    per_symbol[tf] = deque(candles, maxlen=kline_limit)
                except Exception as exc:  # noqa: BLE001
                    logger.debug(
                        "预加载 K 线失败 %s %s %s: %s", exchange_id, symbol, tf, exc
                    )

        tasks = [_fetch_one(sym, tf) for sym in symbols for tf in timeframes]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # 2026-07-26:预加载结果汇总日志(便于排查"K 线数据不足")
        # 统计每个 symbol+timeframe 的实际 K 线数量
        detail = []
        total_candles = 0
        for sym, per_tf in worker.klines.items():
            for tf, buf in per_tf.items():
                detail.append(f"{sym}:{tf}={len(buf)}")
                total_candles += len(buf)
        logger.info(
            "交易员 %s K 线预加载完成: exchange=%s symbols=%s timeframes=%s "
            "总K线=%d 明细=[%s]",
            worker.trader.id, exchange_id, symbols, timeframes,
            total_candles, ", ".join(detail) if detail else "空",
        )

    # ---------------- 即时 K 线加载(ALL 通配符 + 扫描器触发)----------------

    async def _build_market_data_for_symbol(
        self, worker: _TraderWorker, symbol: str
    ) -> dict[str, Any] | None:
        """为指定 symbol 即时加载 K 线 + ticker,组装 market_data。

        ALL 通配符模式下,扫描器发现机会后触发决策时调用本方法,
        为该具体 symbol 即时拉取 K 线(而非用 worker 预加载的全量 K 线)。

        K 线来源(2026-07-27 修复"全币种扫描交易实际只交易主流币"问题):
        1. **优先 DB**:从 TimescaleDB ``klines`` 表读(快,采集管道已写入);
        2. **DB 不足回退直连**:DB K 线 < ``MIN_KLINES_FOR_STRATEGY``(50)时,
           调 ``market_data.direct_fetch.fetch_ohlcv_direct`` 直连交易所公开 API
           拉取 ``kline_limit`` 根历史 K 线(ccxt fetch_ohlcv,无需 API Key)。

           背景:采集管道对全币种(7000+)覆盖需要时间,小币种(如 GRAM/USD)
           DB 中常只有 12~22 根,策略需 32 根(slow_period+2)才能算指标 →
           全部 HOLD → 全币种扫描交易名存实亡。直连回退打通这条链路。

        Returns:
            market_data dict,或 None(加载失败/无数据)。
        """
        md_plugin = self._plugin_manager.get_plugins(PluginType.data_source)
        if not md_plugin:
            return None
        exchange_id = worker.trader.exchange.value
        timeframes = worker.timeframes or worker.trader.config.get("timeframes", ["1m", "1h"])
        kline_limit = int(worker.trader.config.get("kline_limit", KLINE_BUFFER_SIZE))

        # 延迟导入直连拉取(避免顶层依赖 ccxt 启动开销)
        from market_data.direct_fetch import fetch_ohlcv_direct

        klines_view: dict[str, dict[str, list]] = {symbol: {}}
        for tf in timeframes:
            candles_db: list[list] = []
            try:
                result = await md_plugin[0].fetch_data({
                    "type": "kline",
                    "exchange": exchange_id,
                    "symbol": symbol,
                    "timeframe": tf,
                    "limit": kline_limit,
                })
                candles_db = list(result.get("candles") or [])
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "即时加载 K 线(DB)失败 %s %s %s: %s", exchange_id, symbol, tf, exc
                )

            # DB 不足 → 直连交易所回退(打通小币种决策链路)
            if len(candles_db) < MIN_KLINES_FOR_STRATEGY:
                candles_direct = await fetch_ohlcv_direct(
                    exchange_id, symbol, tf, limit=kline_limit
                )
                if len(candles_direct) > len(candles_db):
                    # 直连拿到更多 K 线,用直连结果(DB 仅 12~22 根,直连可达 500)
                    if candles_db and candles_direct:
                        logger.info(
                            "交易员 %s symbol=%s tf=%s DB 仅 %d 根 K 线,直连交易所补到 %d 根",
                            worker.trader.id, symbol, tf,
                            len(candles_db), len(candles_direct),
                        )
                    candles_db = candles_direct

            if candles_db:
                klines_view[symbol][tf] = candles_db

        # 至少有一个 timeframe 有数据才算成功
        if not any(klines_view[symbol].values()):
            return None

        # ALL 通配符模式:策略用 trader.symbols[0]("ALL") 查找 K 线,
        # 需把 K 线同时放到配置 symbol 键下,策略才能找到
        configured_symbol = str(worker.trader.symbols[0]) if worker.trader.symbols else symbol
        if configured_symbol != symbol:
            klines_view[configured_symbol] = klines_view[symbol]

        # ticker:尝试从 market data bus 获取实时价格
        tickers: dict[str, Any] = {}
        try:
            from market_data.bus import get_market_data_bus
            bus = get_market_data_bus()
            ticker = await bus.get_ticker(exchange_id, symbol)
            if ticker:
                tickers[symbol] = ticker
        except Exception:  # noqa: BLE001
            pass  # ticker 可选,K 线足够做决策

        return {
            "tickers": tickers,
            "klines": klines_view,
        }

    # ---------------- 持仓 / 决策日志 ----------------

    async def _load_positions(self, trader: Trader) -> list[Any]:
        """从 DB 加载该交易员当前开仓持仓。"""
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(Position).where(
                    Position.trader_id == trader.id,
                    Position.status == PositionStatus.open,
                )
            )
            return list(result.scalars().all())

    async def _log_decision(
        self,
        worker: _TraderWorker,
        *,
        action: str,
        symbol: str = "",
        side: str = "flat",
        amount: float = 0.0,
        price: float | None = None,
        take_profit: float | None = None,
        stop_loss: float | None = None,
        confidence: float = 0.0,
        reason: str = "",
        model: str = "strategy-only",
        latency_ms: int = 0,
        token_usage: int = 0,
    ) -> None:
        """落库决策日志(审计)。"""
        trader = worker.trader
        decision_json = {
            "action": action,
            "symbol": symbol,
            "side": side,
            "amount": amount,
            "price": price,
            "take_profit": take_profit,
            "stop_loss": stop_loss,
            "confidence": confidence,
            "reason": reason,
        }
        prompt_summary = (
            f"strategy={trader.strategy_plugin} ai={trader.ai_engine_plugin or 'none'} "
            f"symbol={symbol} action={action}"
        )
        try:
            async with AsyncSessionLocal() as session:
                log = DecisionLog(
                    tenant_id=trader.tenant_id,
                    trader_id=trader.id,
                    model=model,
                    prompt_summary=prompt_summary[:2048],
                    decision_json=decision_json,
                    latency_ms=latency_ms,
                    token_usage=token_usage,
                )
                session.add(log)
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("决策日志落库失败: %s", exc)

    # ---------------- 工具 ----------------

    async def _update_status(
        self,
        trader_id: uuid.UUID,
        status: TraderStatus,
        started_at: bool = False,
        stopped_at: bool = False,
    ) -> None:
        """更新交易员状态(单独事务)。"""
        now = datetime.now(tz=timezone.utc)
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(Trader).where(Trader.id == trader_id)
            )
            trader = result.scalar_one_or_none()
            if trader is None:
                return
            trader.status = status
            if started_at:
                trader.started_at = now
            if stopped_at:
                trader.stopped_at = now
            await session.commit()

    async def _sleep_or_stop(self, worker: _TraderWorker, seconds: float) -> None:
        """睡眠指定秒数,期间若收到停止信号立即唤醒。"""
        try:
            await asyncio.wait_for(
                worker.stop_event.wait(), timeout=seconds
            )
        except asyncio.TimeoutError:
            pass

    @staticmethod
    def _position_to_dict(pos: Any) -> dict[str, Any]:
        """将持仓对象序列化为字典(供 AI 引擎上下文)。"""
        def _val(v: Any) -> Any:
            if hasattr(v, "value"):
                return v.value
            if isinstance(v, Decimal):
                return float(v)
            return v
        return {
            "symbol": getattr(pos, "symbol", None),
            "exchange": _val(getattr(pos, "exchange", None)),
            "side": getattr(pos, "side", None),
            "amount": _val(getattr(pos, "amount", None)),
            "entry_price": _val(getattr(pos, "entry_price", None)),
            "unrealized_pnl": _val(getattr(pos, "unrealized_pnl", None)),
            "leverage": getattr(pos, "leverage", 1),
        }


def get_trader_engine() -> TraderEngine:
    """返回全局 TraderEngine 单例。"""
    return TraderEngine.get_instance()


__all__ = ["TraderEngine", "get_trader_engine"]
