"""CCXT 行情订阅器:多交易所多币种实时行情采集,双模式(WebSocket 优先 / REST 兜底)。

设计要点:
- 模式 A(优先):若交易所(ccxt)支持 watch_ticker / watch_order_book / watch_trades /
  watch_ohlcv,则使用 WebSocket 长连接(ccxt Pro 能力,ccxt 4.x 开源版部分交易所可用)。
- 模式 B(兜底):用 REST 轮询(fetch_ticker / fetch_ohlcv / fetch_order_book)配合 asyncio
  定时器,间隔可配(默认 ticker/order_book 1s,K 线依赖时间框架)。
- 断连自动重连:WebSocket 任务用指数退避重连(1s→60s 上限),记录重连次数并上报健康监控。
- 心跳监控:每条真实数据到达即上报 health_monitor.record_update(数据驱动心跳);
  超时由 MarketDataHealthMonitor 检测并标记 stale。
- 绝不伪造行情:连接断开时仅记录日志、标记 stale,不生成任何合成数据。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Callable, Coroutine

import ccxt.async_support as ccxt_async

from common.ccxt_proxy import apply_proxy

# 2026-07-28 修复:优先使用 ccxt.pro 实例化交易所。
# 此前固定用 ccxt.async_support,其 has 中 watch_* 为 False(ccxt 4.x 开源版
# watch_* 仅在 ccxt.pro 提供)→ binance/okx 全部降级 REST 轮询,成交流水
# (watch_trades)在 REST 兜底中无对应循环 → 前端行情看板成交流水恒为 0,
# 且数百交易对 REST 轮询直接打爆 OKX 50011 限频。ccxt.pro 缺失时降级 async_support。
try:  # pragma: no cover - 环境依赖
    import ccxt.pro as ccxt_pro
except Exception:  # noqa: BLE001
    ccxt_pro = None  # type: ignore[assignment]
from common.config import settings
from market_data.normalizer import (
    normalize_kline,
    normalize_order_book,
    normalize_ticker,
    normalize_trade,
    timeframe_to_ms,
)

if TYPE_CHECKING:
    from market_data.bus import MarketDataBus
    from market_data.health import MarketDataHealthMonitor

logger = logging.getLogger(__name__)

# ccxt.has 中 watch_* 能力的键名
_WATCH_TICKER = "watchTicker"
_WATCH_ORDER_BOOK = "watchOrderBook"
_WATCH_TRADES = "watchTrades"
_WATCH_OHLCV = "watchOHLCV"

# 零参协程工厂类型(用于带重连的循环包装)
_CoroFactory = Callable[[], Coroutine[Any, Any, None]]

# 全币种自动发现刷新间隔(秒),默认 1 小时
DISCOVER_REFRESH_INTERVAL_SEC: float = 3600.0

# 主流币种 base(自动发现订阅优先级加权用);覆盖 BTC/ETH/BNB/SOL 等高流动性币
_MAINSTREAM_BASES: frozenset[str] = frozenset({
    "BTC", "ETH", "BNB", "SOL", "XRP", "ADA", "DOGE", "AVAX", "DOT", "LINK",
    "MATIC", "TRX", "LTC", "BCH", "ATOM", "UNI", "ETC", "XLM", "ICP", "FIL",
    "ARB", "OP", "APT", "NEAR", "INJ", "SUI", "TIA", "SEI", "RUNE", "AAVE",
})


class MarketDataSubscriber:
    """多交易所行情订阅器,采集并归一化行情后发布到行情总线。

    Args:
        exchanges: 交易所 id 列表(如 ["binance", "okx"]),需与 ccxt 类名小写一致。
        symbols: 统一交易对列表(ccxt 统一符号,如 ["BTC/USDT", "ETH/USDT"])。
        timeframes: K 线周期列表(如 ["1m", "5m", "1h"])。
        bus: 行情总线实例,归一化后的行情通过 bus.publish 发布。
        health_monitor: 可选的健康监控器,用于记录数据心跳与重连。
        poll_interval_sec: REST 兜底轮询间隔(秒),默认取配置。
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
        # 后台任务集合
        self._tasks: list[asyncio.Task[None]] = []
        self._running = False
        # 重连次数:exchange id -> count
        self._reconnect_counts: dict[str, int] = {}
        # 每交易所行情流运行模式:"watch" | "rest"
        self._stream_modes: dict[str, str] = {}
        # 每交易所 watch 能力(ticker/book/trades 与 ohlcv 分开记录,供动态新增符号复用)
        self._stream_watch: dict[str, bool] = {}
        self._ohlcv_watch: dict[str, bool] = {}
        # 全币种自动发现:行情订阅默认 mainnet;后台定期刷新任务
        self._is_testnet: bool = False
        self._discover_task: asyncio.Task[None] | None = None

    # ---------------- 生命周期 ----------------

    async def start(self) -> None:
        """启动所有交易所的行情订阅任务。"""
        if self._running:
            return
        self._running = True
        for exchange_id in self._exchange_ids:
            exchange = await self._create_exchange(exchange_id)
            if exchange is None:
                logger.error("[subscriber] 跳过不支持的交易所: %s", exchange_id)
                continue
            self._exchanges[exchange_id] = exchange

            stream_watch = self._has_watch(
                exchange, _WATCH_TICKER, _WATCH_ORDER_BOOK, _WATCH_TRADES
            )
            ohlcv_watch = self._has_watch(exchange, _WATCH_OHLCV)
            self._stream_modes[exchange_id] = "watch" if stream_watch else "rest"
            self._stream_watch[exchange_id] = stream_watch
            self._ohlcv_watch[exchange_id] = ohlcv_watch
            logger.info(
                "[subscriber] 交易所 %s:行情流=%s,K线=%s",
                exchange_id,
                "watch" if stream_watch else "rest",
                "watch" if ohlcv_watch else "rest",
            )

            for symbol in self._symbols:
                self._spawn_symbol_streams(exchange_id, exchange, symbol)

        logger.info(
            "[subscriber] 已启动 %d 个交易所的行情采集任务",
            len(self._exchanges),
        )
        # 全币种自动发现:定期拉取交易所新交易对并补充订阅(每小时刷新)
        self._discover_task = asyncio.create_task(
            self._discover_loop(), name="md-discover"
        )

    async def stop(self) -> None:
        """停止所有订阅任务并关闭交易所连接。"""
        self._running = False
        if self._discover_task is not None:
            self._discover_task.cancel()
            try:
                await self._discover_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._discover_task = None
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for exchange_id, exchange in self._exchanges.items():
            try:
                await exchange.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[subscriber] 关闭交易所 %s 连接失败: %s", exchange_id, exc)
        self._exchanges.clear()
        logger.info("[subscriber] 已停止所有行情采集任务")

    # ---------------- 工具方法 ----------------

    async def _create_exchange(self, exchange_id: str) -> Any | None:
        """根据 id 创建交易所实例(优先 ccxt.pro 以启用 watch_*,含 VPN 代理注入)。"""
        cls = getattr(ccxt_pro, exchange_id, None) if ccxt_pro is not None else None
        if cls is None:
            cls = getattr(ccxt_async, exchange_id, None)
        if cls is None:
            return None
        try:
            # solo-019 S-7(2026-07-26):注入 VPN 代理(与 all_tickers / rest_fallback /
            # connection_manager 同款 apply_proxy)。此前裸 ccxt 实例未走代理,
            # 国内本地开发 WS 订阅 watch_ticker / watch_order_book 直连交易所
            # 全部失败,实时行情流降级为空(REST fallback 也因 rest_fallback 单独
            # 已注入代理而正常,造成 watch 模式静默不可用)。
            config: dict[str, Any] = {"enableRateLimit": True}
            await apply_proxy(config)
            instance = cls(config)
            # 2026-07-28 修复:ccxt.pro watch_* 依赖已加载的 markets(REST fetch_*
            # 会惰性加载,watch_* 在 okx 等交易所直接抛 "markets not loaded"
            # 并进入无限重连)。创建后显式预热一次,load_markets 幂等。
            try:
                await instance.load_markets()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[subscriber] 交易所 %s load_markets 失败(watch 可能重连): %s",
                    exchange_id, exc,
                )
            return instance
        except Exception as exc:  # noqa: BLE001
            logger.error("[subscriber] 创建交易所 %s 实例失败: %s", exchange_id, exc)
            return None

    def _has_watch(self, exchange: Any, *keys: str) -> bool:
        """检测交易所是否支持指定的 watch_* 能力。"""
        has = getattr(exchange, "has", {}) or {}
        return all(bool(has.get(k)) for k in keys)

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        """创建并登记一个后台任务。"""
        self._tasks.append(asyncio.create_task(coro))

    def _spawn_reconnect(self, exchange_id: str, name: str, factory: _CoroFactory) -> None:
        """创建一个带指数退避重连的 WebSocket 任务。"""
        self._tasks.append(
            asyncio.create_task(
                self._with_reconnect(exchange_id, name, factory),
                name=f"md-{name}",
            )
        )

    def _spawn_symbol_streams(
        self, exchange_id: str, exchange: Any, symbol: str
    ) -> None:
        """为单个交易对 spawn 行情流(ticker/book/trades)+ K 线订阅任务。

        依据已记录的 watch 能力选择 WebSocket 或 REST 模式;供 ``start`` 与
        动态发现新增符号复用,不破坏已有订阅。
        """
        stream_watch = self._stream_watch.get(exchange_id, False)

        if stream_watch:
            self._spawn_reconnect(
                exchange_id,
                f"watch-ticker-{symbol}",
                lambda e=exchange, s=symbol: self._watch_ticker_loop(exchange_id, e, s),
            )
            self._spawn_reconnect(
                exchange_id,
                f"watch-book-{symbol}",
                lambda e=exchange, s=symbol: self._watch_order_book_loop(exchange_id, e, s),
            )
            self._spawn_reconnect(
                exchange_id,
                f"watch-trades-{symbol}",
                lambda e=exchange, s=symbol: self._watch_trades_loop(exchange_id, e, s),
            )
        else:
            # 2026-07-26 BUG-续:per-symbol fetch_ticker 与 AllTickersPoller 的
            # fetch_tickers()(单次拉全所)完全重复,直接导致 OKX 50011 限频。
            # AllTickersPoller 已覆盖全量 ticker(每 30s 一次),故默认不再 spawn
            # per-symbol ticker 轮询;仅保留 order_book + ohlcv(AllTickersPoller 不覆盖)。
            # 若 AllTickersPoller 被禁用,设 market_data_per_symbol_ticker_poll=True 回退。
            if getattr(settings, "market_data_per_symbol_ticker_poll", False):
                self._spawn(self._rest_ticker_loop(exchange_id, exchange, symbol))
            self._spawn(self._rest_order_book_loop(exchange_id, exchange, symbol))

        for timeframe in self._timeframes:
            # 2026-07-28 修复:K 线一律走 REST 轮询,即使交易所支持 watchOHLCV。
            # 实测 110 符号 × 4 周期 = 440 条 ohlcv WS 订阅经代理全部
            # Connection timeout,重连风暴直接把 FastAPI 事件循环饿死
            # (/health 7s+,前端 15s 超时全灭)。ticker/book/trades 保持 WS
            # (3 条/符号量级可控),ohlcv REST 间隔为 tf/4(1m→15s),
            # 请求量远低于阈值,且不阻塞实时性要求低的 K 线增量。
            self._spawn(self._rest_ohlcv_loop(exchange_id, exchange, symbol, timeframe))

    def _touch(self, exchange_id: str, symbol: str) -> None:
        """收到真实数据时上报心跳(数据驱动健康监控)。"""
        if self._health is not None:
            self._health.record_update(exchange_id, symbol)

    async def _with_reconnect(self, exchange_id: str, name: str, factory: _CoroFactory) -> None:
        """带指数退避重连的任务包装器。

        `factory` 每次调用返回一个新的(无限循环)协程;异常时按指数退避重连,
        记录重连次数并上报 health_monitor。CancelledError 直接向上传播。
        """
        base_delay = 1.0
        max_delay = 60.0
        while self._running:
            try:
                await factory()
                if self._running:
                    # 正常返回(理论上 watch 循环不会主动退出),准备重连
                    logger.info("[subscriber] %s@%s 任务退出,准备重连", name, exchange_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._reconnect_counts[exchange_id] = self._reconnect_counts.get(exchange_id, 0) + 1
                count = self._reconnect_counts[exchange_id]
                delay = min(base_delay * (2 ** min(count, 6)), max_delay)
                logger.warning(
                    "[subscriber] %s@%s 连接异常(%s),第 %d 次重连,%.1fs 后重试",
                    name,
                    exchange_id,
                    exc,
                    count,
                    delay,
                )
                if self._health is not None:
                    self._health.record_reconnect(exchange_id)
                try:
                    await asyncio.sleep(delay)
                except asyncio.CancelledError:
                    raise

    # ---------------- 模式 A:WebSocket watch 循环 ----------------

    async def _watch_ticker_loop(self, exchange_id: str, exchange: Any, symbol: str) -> None:
        while self._running:
            raw = await exchange.watch_ticker(symbol)
            feed = normalize_ticker(exchange_id, symbol, raw)
            self._touch(exchange_id, symbol)
            await self._bus.publish(feed)

    async def _watch_order_book_loop(
        self, exchange_id: str, exchange: Any, symbol: str
    ) -> None:
        while self._running:
            raw = await exchange.watch_order_book(symbol)
            feed = normalize_order_book(exchange_id, symbol, raw)
            self._touch(exchange_id, symbol)
            await self._bus.publish(feed)

    async def _watch_trades_loop(self, exchange_id: str, exchange: Any, symbol: str) -> None:
        while self._running:
            trades = await exchange.watch_trades(symbol)
            for raw in trades or []:
                feed = normalize_trade(exchange_id, symbol, raw)
                if feed is None:  # M6:无效 trade 跳过
                    continue
                self._touch(exchange_id, symbol)
                await self._bus.publish(feed)

    async def _watch_ohlcv_loop(
        self, exchange_id: str, exchange: Any, symbol: str, timeframe: str
    ) -> None:
        while self._running:
            candles = await exchange.watch_ohlcv(symbol, timeframe)
            for raw in candles or []:
                feed = normalize_kline(exchange_id, symbol, timeframe, raw)
                if feed is None:  # M6:无效 K 线(0/NaN/负价)跳过,不发布到总线
                    continue
                self._touch(exchange_id, symbol)
                await self._bus.publish(feed)

    # ---------------- 模式 B:REST 轮询循环(错误内吞,持续重试) ----------------

    async def _rest_ticker_loop(self, exchange_id: str, exchange: Any, symbol: str) -> None:
        while self._running:
            try:
                raw = await exchange.fetch_ticker(symbol)
                feed = normalize_ticker(exchange_id, symbol, raw)
                self._touch(exchange_id, symbol)
                await self._bus.publish(feed)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[subscriber] %s fetch_ticker(%s) 失败: %s", exchange_id, symbol, exc
                )
            await asyncio.sleep(self._poll_interval)

    async def _rest_order_book_loop(
        self, exchange_id: str, exchange: Any, symbol: str
    ) -> None:
        while self._running:
            try:
                raw = await exchange.fetch_order_book(symbol)
                feed = normalize_order_book(exchange_id, symbol, raw)
                self._touch(exchange_id, symbol)
                await self._bus.publish(feed)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[subscriber] %s fetch_order_book(%s) 失败: %s", exchange_id, symbol, exc
                )
            await asyncio.sleep(self._poll_interval)

    async def _rest_ohlcv_loop(
        self, exchange_id: str, exchange: Any, symbol: str, timeframe: str
    ) -> None:
        # K 线轮询间隔:取时间框架的 1/4,夹在 [poll_interval, 300s] 之间
        tf_ms = timeframe_to_ms(timeframe)
        interval = (
            max(self._poll_interval, min(tf_ms / 1000.0 / 4.0, 300.0))
            if tf_ms
            else self._poll_interval
        )
        while self._running:
            try:
                candles = await exchange.fetch_ohlcv(symbol, timeframe, limit=2)
                for raw in candles or []:
                    feed = normalize_kline(exchange_id, symbol, timeframe, raw)
                    if feed is None:  # M6:无效 K 线跳过
                        continue
                    self._touch(exchange_id, symbol)
                    await self._bus.publish(feed)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[subscriber] %s fetch_ohlcv(%s %s) 失败: %s",
                    exchange_id,
                    symbol,
                    timeframe,
                    exc,
                )
            await asyncio.sleep(interval)

    # ---------------- 状态查询 ----------------

    def reconnect_count(self, exchange_id: str) -> int:
        """返回某交易所累计重连次数。"""
        return self._reconnect_counts.get(exchange_id, 0)

    def mode_of(self, exchange_id: str) -> str:
        """返回某交易所行情流的运行模式('watch' / 'rest')。"""
        return self._stream_modes.get(exchange_id, "rest")

    # ---------------- 全币种自动发现 ----------------

    async def discover_and_subscribe(
        self, exchange: str, is_testnet: bool = False
    ) -> list[str]:
        """全币种自动发现:拉取交易所全部活跃交易对并落库 Instrument 表,
        并将**优先级最高**的前 N 个符号加入 REST 订阅列表。

        委托 ``ConnectionManager.discover_all_symbols`` 落库 Instrument 表
        (全量 5440+ 符号,供 /market 页搜索/展示);但仅前
        ``settings.market_data_subscribe_max_symbols`` 个符号进入 per-symbol REST
        订阅(order_book / OHLCV),避免 32640 并发任务导致 429 Too Many Requests。
        全量 ticker 数据由 ``AllTickersPoller`` 用单次 ``fetch_tickers()`` 覆盖。

        优先级排序(稳定):USDT 报价 > USDC/USD 报价 > 其他;主流币(BTC/ETH/...)
        优先;同优先级按 symbol 字典序。期权 symbol 跳过(REST 不兼容,走 /options)。
        """
        from execution.connection_manager import get_connection_manager

        try:
            discovered = await get_connection_manager().discover_all_symbols(
                exchange, is_testnet=is_testnet
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[subscriber] %s 全币种发现失败: %s", exchange, exc)
            return []

        # 2026-07-26 BUG 修复:过滤期权 + 按优先级排序 + 应用订阅上限
        # 期权 symbol 跳过(REST fetch_ticker/fetch_ohlcv/fetch_order_book 对期权
        # 抛 "can only concatenate str (not NoneType) to str",ccxt URL 构造不兼容)。
        candidates: list[tuple[int, str, str]] = []
        for item in discovered:
            symbol = item.get("symbol", "")
            mtype = item.get("type", "spot")
            if mtype == "option" or not symbol:
                continue
            quote = item.get("quote", "")
            # 优先级:USDT(0) > USDC/USD/FDUSD(1) > 其他(2);主流币再 -1
            if quote == "USDT":
                prio = 0
            elif quote in ("USDC", "USD", "FDUSD"):
                prio = 1
            else:
                prio = 2
            base = item.get("base", "")
            if base in _MAINSTREAM_BASES:
                prio -= 1
            candidates.append((prio, symbol, quote))

        # 稳定排序:按 (prio, symbol) 升序;同 prio 按字典序保证幂等
        candidates.sort(key=lambda x: (x[0], x[1]))

        max_subs = int(getattr(settings, "market_data_subscribe_max_symbols", 100))
        if max_subs <= 0:
            # 用户显式禁用自动发现符号进入订阅
            logger.info(
                "[subscriber] %s 发现 %d 个候选符号,但 market_data_subscribe_max_symbols=0 "
                "已禁用自动订阅(全量已落库 Instrument 表)",
                exchange,
                len(candidates),
            )
            return []

        existing = set(self._symbols)
        exchange_obj = self._exchanges.get(exchange)
        new_subscribed: list[str] = []
        for _, symbol, _quote in candidates:
            if len(new_subscribed) >= max_subs:
                break
            if symbol in existing:
                continue
            existing.add(symbol)
            self._symbols.append(symbol)
            new_subscribed.append(symbol)
            # 已启动则为新符号 spawn 订阅任务(扩展来源,不影响已有订阅)
            if self._running and exchange_obj is not None:
                self._spawn_symbol_streams(exchange, exchange_obj, symbol)

        if new_subscribed:
            logger.info(
                "[subscriber] %s 发现 %d 个候选,新增订阅 %d 个(上限 %d,总计 %d)",
                exchange,
                len(candidates),
                len(new_subscribed),
                max_subs,
                len(self._symbols),
            )
        return new_subscribed

    async def _discover_loop(self) -> None:
        """定期(每小时)对每个已建连交易所运行全币种发现,补充新交易对订阅。

        单交易所发现失败不影响其他交易所;整体异常不终止循环(自愈)。
        """
        # 首次启动后等待一小段,避免与 start() 并发建连抢占
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            raise
        while self._running:
            for exchange_id in list(self._exchanges.keys()):
                if not self._running:
                    break
                try:
                    await self.discover_and_subscribe(exchange_id, self._is_testnet)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[subscriber] %s 全币种发现循环异常: %s", exchange_id, exc
                    )
            try:
                await asyncio.sleep(DISCOVER_REFRESH_INTERVAL_SEC)
            except asyncio.CancelledError:
                raise
