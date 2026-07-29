"""行情数据采集管道启动器(2026-07-25 集成,P0-1 根因修复)。

**背景**:lifespan 之前从未启动行情采集,导致 Instrument 表 / Kline 表永远空,
热力图 / K线图 / 市场页全无数据(用户感知"所有交易所没联通上")。

**职责**:
1. 启动时对主网公开交易所跑 ``discover_all_symbols`` 填 Instrument 表(异步,不阻塞就绪);
2. 启动 ``MarketDataBus`` + ``RestFallbackPoller`` 持续拉 ticker/orderbook/kline 落库;
3. 每小时重跑 discover 同步新增/下市交易对;
4. 停机时优雅关闭 poller / bus。

**设计原则**:
- 零硬编码:交易所/币种/周期/间隔全部读 settings,可由 .env 覆盖;
- 不阻塞应用就绪:discover 与 poller 均在后台 task,启动失败仅日志;
- 失败自愈:poller 内部 try/except 持续重试,单币种失败不影响其他;
- 仅主网公开接口:discover 用 fetch_markets(无需 Key),poller 也用裸 ccxt 实例
  (REST 公开行情接口,无需租户 ApiKey)。
"""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from common.config import settings

if TYPE_CHECKING:
    from market_data.bus import MarketDataBus
    from market_data.rest_fallback import RestFallbackPoller

logger = logging.getLogger(__name__)


class MarketDataIngestion:
    """行情采集管道单例:管理 discover + bus + poller 生命周期。

    幂等 start;停机时按相反顺序 stop(poller → bus)。
    """

    _instance: "MarketDataIngestion | None" = None

    def __new__(cls) -> "MarketDataIngestion":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False  # type: ignore[attr-defined]
        return cls._instance

    def __init__(self) -> None:
        if getattr(self, "_initialized", False):
            return
        self._initialized = True  # type: ignore[attr-defined]
        self._bus: "MarketDataBus | None" = None
        self._poller: "RestFallbackPoller | None" = None
        self._all_tickers: "AllTickersPoller | None" = None
        self._discover_task: asyncio.Task[None] | None = None
        self._running = False

    @classmethod
    def get_instance(cls) -> "MarketDataIngestion":
        return cls()

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    async def start(self) -> None:
        """启动采集管道:discover(后台)+ bus + poller。

        不阻塞调用方:discover 作为后台 task,poller 各 symbol 独立 task。
        """
        if self._running:
            return
        self._running = True

        # 1. 启动 MarketDataBus(行情发布订阅总线)
        try:
            from market_data.bus import MarketDataBus

            self._bus = MarketDataBus()
            await self._bus.start()
            logger.info("[ingestion] MarketDataBus 已启动,后端=%s", self._bus.backend)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ingestion] MarketDataBus 启动失败: %s", exc)
            self._bus = None

        # 2. 启动 RestFallbackPoller(用裸 ccxt 拉公开行情,无需 Key)
        try:
            from market_data.rest_fallback import RestFallbackPoller

            exchanges = list(settings.market_data_default_exchanges)
            symbols = list(settings.market_data_default_symbols)
            timeframes = list(settings.market_data_default_timeframes)

            if not exchanges or not symbols:
                logger.warning(
                    "[ingestion] 跳过 poller:配置为空 exchanges=%s symbols=%s",
                    exchanges, symbols,
                )
            elif self._bus is None:
                logger.warning("[ingestion] 跳过 poller:MarketDataBus 未启动")
            else:
                self._poller = RestFallbackPoller(
                    exchanges=exchanges,
                    symbols=symbols,
                    timeframes=timeframes,
                    bus=self._bus,
                )
                await self._poller.start()
                logger.info(
                    "[ingestion] RestFallbackPoller 已启动: %d 所 × %d 币 × %d 周期",
                    len(exchanges), len(symbols), len(timeframes),
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ingestion] RestFallbackPoller 启动失败: %s", exc)
            self._poller = None

        # 2b. 启动 AllTickersPoller(fetch_tickers 一次拉全所全币对 + 持久化)
        try:
            from market_data.all_tickers import AllTickersPoller

            self._all_tickers = AllTickersPoller(
                exchanges=list(settings.market_data_default_exchanges),
                bus=self._bus,
            )
            await self._all_tickers.start()
            logger.info(
                "[ingestion] AllTickersPoller 已启动: %d 个交易所(全币种快照采集)",
                len(settings.market_data_default_exchanges),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ingestion] AllTickersPoller 启动失败: %s", exc)
            self._all_tickers = None

        # 3. 后台 discover_all_symbols(首次 + 周期重跑),不阻塞应用就绪
        try:
            self._discover_task = asyncio.create_task(
                self._discover_loop(),
                name="md-discover-loop",
            )
            logger.info("[ingestion] discover 后台任务已启动")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ingestion] discover 后台任务启动失败: %s", exc)

    async def _discover_loop(self) -> None:
        """周期性发现交易对:启动后立即跑一次,之后每小时重跑。

        discover 用 fetch_markets(公开接口,无需租户 ApiKey),
        失败仅日志,不影响其他交易所。
        """
        from execution.connection_manager import get_connection_manager

        interval = settings.market_data_discover_interval_sec
        # 仅对主网公开交易所做 discover(testnet 通常交易对少且不稳定)
        exchanges = list(settings.market_data_default_exchanges)

        while self._running:
            for exchange_id in exchanges:
                try:
                    cm = get_connection_manager()
                    new_syms = await cm.discover_all_symbols(exchange_id, is_testnet=False)
                    logger.info(
                        "[ingestion] discover %s 完成:同步 %d 个交易对",
                        exchange_id, len(new_syms),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[ingestion] discover %s 失败: %s", exchange_id, exc
                    )
            # 等待下一轮(每小时)
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                raise

    async def stop(self) -> None:
        """优雅停止:all-tickers → poller → bus → discover task。

        主动取消后台任务时收到的 ``asyncio.CancelledError`` 视为正常停止信号,
        **不向上 re-raise**——否则会污染 lifespan teardown 链路,导致测试 fixture
        清理时报 ``CancelledError`` error(详见 conftest._LifespanManager)。
        被取消的任务在 ``_discover_loop`` 内部已经正确处理 CancelledError 并退出,
        本方法只需等待其结束即可。
        """
        self._running = False
        if self._discover_task is not None and not self._discover_task.done():
            self._discover_task.cancel()
            try:
                await self._discover_task
            except asyncio.CancelledError:
                # 主动 cancel 触发的正常停止流程,不向上抛
                logger.debug("[ingestion] discover 任务已取消(正常停止)")
            except Exception as exc:  # noqa: BLE001
                logger.warning("[ingestion] 停止 discover 任务异常: %s", exc)
            self._discover_task = None
        if self._all_tickers is not None:
            try:
                await self._all_tickers.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[ingestion] 停止 AllTickersPoller 异常: %s", exc)
            self._all_tickers = None
        if self._poller is not None:
            try:
                await self._poller.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[ingestion] 停止 poller 异常: %s", exc)
            self._poller = None
        if self._bus is not None:
            try:
                await self._bus.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[ingestion] 停止 bus 异常: %s", exc)
            self._bus = None
        logger.info("[ingestion] 行情采集管道已停止")


def get_ingestion() -> MarketDataIngestion:
    """返回全局单例。"""
    return MarketDataIngestion.get_instance()


__all__ = ["MarketDataIngestion", "get_ingestion"]
