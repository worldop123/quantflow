"""REST 兜底轮询器:当 WebSocket 不可用或持续 stale 时,用 ccxt REST 接口轮询行情。

使用场景:
- subscriber 启动时检测到交易所不支持 watch_*,直接走 REST(由 subscriber 内部处理);
- 运行中 WebSocket 持续 stale 时,由 MarketDataHealthMonitor 的 stale 回调启动本兜底器,
  针对特定 exchange+symbol 切换到 REST 轮询。

绝不伪造数据:所有行情来自交易所真实 REST 返回;失败时仅记录日志,不生成合成数据。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

import ccxt
import ccxt.async_support as ccxt_async

from common.ccxt_proxy import apply_proxy
from common.config import settings
from market_data.normalizer import (
    normalize_kline,
    normalize_order_book,
    normalize_ticker,
    timeframe_to_ms,
)

if TYPE_CHECKING:
    from market_data.bus import MarketDataBus
    from market_data.health import MarketDataHealthMonitor

logger = logging.getLogger(__name__)

# 2026-07-26 STAB-续3:网络失败熔断。
# 此前 VPN 宕机时,RestFallbackPoller 的 120 个并发轮询任务(ticker+orderbook+ohlcv)
# 每个 poll_interval(3s)重试一次,全部立即失败(连接被拒/超时)。重试风暴占满共享
# HTTP 连接池,导致不相关业务端点(/admin/tenants /ai/decisions 等)返回 500。
# 现按交易所维度熔断:连续 NET_FAIL_THRESHOLD 次网络失败 → 冷却 NET_COOLDOWN_SEC 秒,
# 期间跳过该交易所所有 fetch,避免重试风暴拖垮连接池。与 GhostPatrol/PositionAggregator
# 的鉴权熔断(3/600s)同款机制,符合 project_memory 约束。
NET_FAIL_THRESHOLD: int = 3
NET_COOLDOWN_SEC: float = 600.0  # 10 分钟

# ccxt 网络层异常(连接/超时/交易所不可达),应触发熔断;鉴权与业务错误不在此列。
_NETWORK_ERROR_TYPES: tuple[type[BaseException], ...] = (
    ccxt.NetworkError,
    ccxt.RequestTimeout,
    ccxt.ExchangeNotAvailable,
    ConnectionError,
    TimeoutError,
    OSError,
)


def _is_network_error(exc: BaseException) -> bool:
    """判断异常是否为网络层失败(应触发熔断),而非鉴权/业务错误。"""
    return isinstance(exc, _NETWORK_ERROR_TYPES)


class RestFallbackPoller:
    """REST 轮询兜底器:用 fetch_ticker/fetch_order_book/fetch_ohlcv 周期性拉取行情。

    Args:
        exchanges: 交易所 id 列表。
        symbols: 统一交易对列表。
        timeframes: K 线周期列表。
        bus: 行情总线实例。
        health_monitor: 可选的健康监控器,用于上报数据心跳。
        poll_interval_sec: ticker/order_book 轮询间隔(秒),默认取配置。
    """

    def __init__(
        self,
        exchanges: list[str],
        symbols: list[str],
        timeframes: list[str],
        bus: MarketDataBus,
        health_monitor: MarketDataHealthMonitor | None = None,
        poll_interval_sec: float | None = None,
    ) -> None:
        self._exchange_ids = list(exchanges)
        self._symbols = list(symbols)
        self._timeframes = list(timeframes)
        self._bus = bus
        self._health = health_monitor
        self._poll_interval = poll_interval_sec or settings.market_data_poll_interval_sec
        # exchange id -> ccxt async 实例
        self._exchanges: dict[str, Any] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._running = False
        # 2026-07-26 STAB-续3:按交易所维度的网络熔断状态。
        # key = exchange_id;value = (连续失败次数, 熔断到期 monotonic 时间戳, 0|1)。
        # 第 3 元素:0=计数中,1=已熔断。到期后清除条目自动放行。
        self._net_fails: dict[str, tuple[int, float, int]] = {}

    # ---------------- 网络熔断 ----------------

    def _is_net_tripped(self, exchange_id: str) -> bool:
        """检查该交易所是否处于网络熔断窗口内。

        熔断窗口内跳过所有 fetch,避免 VPN 宕机时 120 任务重试风暴拖垮连接池。
        """
        state = self._net_fails.get(exchange_id)
        if state is None:
            return False
        _fails, cooldown_until, circuit = state
        if circuit == 1:
            if time.monotonic() < cooldown_until:
                return True
            # 熔断到期,清除状态准备重试(半开)
            self._net_fails.pop(exchange_id, None)
        return False

    def _record_net_failure(self, exchange_id: str, detail: str) -> None:
        """记录一次网络失败,达到阈值后熔断该交易所 NET_COOLDOWN_SEC 秒。

        已熔断状态下的后续失败(首轮 120 并发任务在途批量失败)仅静默更新计数,
        不重复记日志,避免单次启动产生上百行"网络熔断"噪声。
        """
        prev = self._net_fails.get(exchange_id)
        already_tripped = prev is not None and prev[2] == 1
        fails = (prev[0] if prev else 0) + 1
        if fails >= NET_FAIL_THRESHOLD:
            cooldown_until = time.monotonic() + NET_COOLDOWN_SEC
            self._net_fails[exchange_id] = (fails, cooldown_until, 1)
            # 仅在首次熔断(0→1 跃迁)时记日志,已熔断则静默
            if not already_tripped:
                logger.warning(
                    "[rest-fallback] %s 网络熔断:连续 %d 次失败,熔断 %.0f 秒。详情:%s",
                    exchange_id,
                    fails,
                    NET_COOLDOWN_SEC,
                    detail,
                )
        else:
            self._net_fails[exchange_id] = (fails, 0.0, 0)

    def _record_net_success(self, exchange_id: str) -> None:
        """网络请求成功,重置该交易所的失败计数。"""
        self._net_fails.pop(exchange_id, None)

    # ---------------- 生命周期 ----------------

    async def start(self) -> None:
        """启动所有交易所的 REST 轮询任务。"""
        if self._running:
            return
        self._running = True
        for exchange_id in self._exchange_ids:
            cls = getattr(ccxt_async, exchange_id, None)
            if cls is None:
                logger.error("[rest-fallback] 不支持的交易所: %s", exchange_id)
                continue
            try:
                rest_config: dict[str, Any] = {"enableRateLimit": True}
                # 代理配置统一注入(2026-07-25 CLEAN-2 抽取到 common.ccxt_proxy.apply_proxy;
                # 2026-07-26 STAB:apply_proxy 改为 async,内置 TCP 探活 + 不可达自动回退直连):
                # 与 connection_manager 一致,国内本地开发走 VPN,海外部署留空直连;
                # VPN 未启动时自动跳过代理注入,避免请求全部失败。
                await apply_proxy(rest_config)
                self._exchanges[exchange_id] = cls(rest_config)
            except Exception as exc:  # noqa: BLE001
                logger.error("[rest-fallback] 创建 %s 实例失败: %s", exchange_id, exc)
                continue
            for symbol in self._symbols:
                # 2026-07-26 BUG-续:per-symbol fetch_ticker 与 AllTickersPoller 的
                # fetch_tickers()(单次拉全所)完全重复,直接导致 OKX 50011 限频。
                # AllTickersPoller 已覆盖全量 ticker(每 30s 一次),故默认不再 spawn
                # per-symbol ticker 轮询;仅保留 order_book + ohlcv(AllTickersPoller 不覆盖)。
                # 若 AllTickersPoller 被禁用,设 market_data_per_symbol_ticker_poll=True 回退。
                if getattr(settings, "market_data_per_symbol_ticker_poll", False):
                    self._tasks.append(
                        asyncio.create_task(
                            self._poll_ticker(exchange_id, symbol),
                            name=f"rest-poll-ticker-{exchange_id}-{symbol}",
                        )
                    )
                self._tasks.append(
                    asyncio.create_task(
                        self._poll_order_book(exchange_id, symbol),
                        name=f"rest-poll-book-{exchange_id}-{symbol}",
                    )
                )
            for symbol in self._symbols:
                for timeframe in self._timeframes:
                    self._tasks.append(
                        asyncio.create_task(
                            self._poll_ohlcv(exchange_id, symbol, timeframe),
                            name=f"rest-poll-ohlcv-{exchange_id}-{symbol}-{timeframe}",
                        )
                    )
        logger.info(
            "[rest-fallback] 已启动 %d 个交易所的 REST 轮询",
            len(self._exchanges),
        )

    async def stop(self) -> None:
        """停止所有轮询任务并关闭交易所连接。"""
        self._running = False
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for exchange in self._exchanges.values():
            try:
                await exchange.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[rest-fallback] 关闭交易所连接失败: %s", exc)
        self._exchanges.clear()
        logger.info("[rest-fallback] 已停止 REST 轮询")

    # ---------------- 轮询循环(错误内吞,持续重试) ----------------

    async def _poll_ticker(self, exchange_id: str, symbol: str) -> None:
        while self._running:
            exchange = self._exchanges.get(exchange_id)
            if exchange is None:
                await asyncio.sleep(self._poll_interval)
                continue
            # 网络熔断检查:VPN 宕机等场景下跳过 fetch,避免重试风暴拖垮连接池
            if self._is_net_tripped(exchange_id):
                await asyncio.sleep(self._poll_interval)
                continue
            try:
                raw = await exchange.fetch_ticker(symbol)
                feed = normalize_ticker(exchange_id, symbol, raw)
                if self._health is not None:
                    self._health.record_update(exchange_id, symbol)
                await self._bus.publish(feed)
                self._record_net_success(exchange_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if _is_network_error(exc):
                    self._record_net_failure(exchange_id, str(exc))
                logger.warning(
                    "[rest-fallback] fetch_ticker(%s %s) 失败: %s", exchange_id, symbol, exc
                )
            await asyncio.sleep(self._poll_interval)

    async def _poll_order_book(self, exchange_id: str, symbol: str) -> None:
        while self._running:
            exchange = self._exchanges.get(exchange_id)
            if exchange is None:
                await asyncio.sleep(self._poll_interval)
                continue
            if self._is_net_tripped(exchange_id):
                await asyncio.sleep(self._poll_interval)
                continue
            try:
                raw = await exchange.fetch_order_book(symbol)
                feed = normalize_order_book(exchange_id, symbol, raw)
                if self._health is not None:
                    self._health.record_update(exchange_id, symbol)
                await self._bus.publish(feed)
                self._record_net_success(exchange_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if _is_network_error(exc):
                    self._record_net_failure(exchange_id, str(exc))
                logger.warning(
                    "[rest-fallback] fetch_order_book(%s %s) 失败: %s", exchange_id, symbol, exc
                )
            await asyncio.sleep(self._poll_interval)

    async def _poll_ohlcv(
        self, exchange_id: str, symbol: str, timeframe: str
    ) -> None:
        # K 线轮询间隔:取时间框架的 1/4,夹在 [poll_interval, 300s] 之间
        tf_ms = timeframe_to_ms(timeframe)
        interval = (
            max(self._poll_interval, min(tf_ms / 1000.0 / 4.0, 300.0))
            if tf_ms
            else self._poll_interval
        )
        while self._running:
            exchange = self._exchanges.get(exchange_id)
            if exchange is None:
                await asyncio.sleep(interval)
                continue
            if self._is_net_tripped(exchange_id):
                await asyncio.sleep(interval)
                continue
            try:
                candles = await exchange.fetch_ohlcv(symbol, timeframe, limit=2)
                for raw in candles or []:
                    feed = normalize_kline(exchange_id, symbol, timeframe, raw)
                    if feed is None:  # M6:无效 K 线(0/NaN/负价)跳过
                        continue
                    if self._health is not None:
                        self._health.record_update(exchange_id, symbol)
                    await self._bus.publish(feed)
                self._record_net_success(exchange_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if _is_network_error(exc):
                    self._record_net_failure(exchange_id, str(exc))
                logger.warning(
                    "[rest-fallback] fetch_ohlcv(%s %s %s) 失败: %s",
                    exchange_id,
                    symbol,
                    timeframe,
                    exc,
                )
            await asyncio.sleep(interval)
