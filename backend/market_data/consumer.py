"""行情消费者:订阅总线,按消息类型分发到下游处理器(AI 决策 / 风控 / 前端 WebSocket 等)。

下游模块通过 MarketDataConsumer.on_ticker / on_order_book / on_trade / on_kline /
on_any 注册处理器;消费者从总线订阅后,依据消息 `type` 路由到对应处理器。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

from market_data.bus import MarketDataBus
from market_data.normalizer import Kline, NormalizedFeed, OrderBook, Ticker, Trade

logger = logging.getLogger(__name__)

# 各类型处理器签名
TickerHandler = Callable[[Ticker], Awaitable[None] | None]
OrderBookHandler = Callable[[OrderBook], Awaitable[None] | None]
TradeHandler = Callable[[Trade], Awaitable[None] | None]
KlineHandler = Callable[[Kline], Awaitable[None] | None]
AnyFeedHandler = Callable[[NormalizedFeed], Awaitable[None] | None]


class MarketDataConsumer:
    """行情分发器:从总线订阅并按类型路由到下游处理器。"""

    def __init__(self, bus: MarketDataBus) -> None:
        self._bus = bus
        self._ticker_handlers: list[TickerHandler] = []
        self._book_handlers: list[OrderBookHandler] = []
        self._trade_handlers: list[TradeHandler] = []
        self._kline_handlers: list[KlineHandler] = []
        self._any_handlers: list[AnyFeedHandler] = []
        self._started = False

    # ---------------- 注册接口 ----------------

    def on_ticker(self, handler: TickerHandler) -> None:
        """注册 Ticker 处理器。"""
        self._ticker_handlers.append(handler)

    def on_order_book(self, handler: OrderBookHandler) -> None:
        """注册 OrderBook 处理器。"""
        self._book_handlers.append(handler)

    def on_trade(self, handler: TradeHandler) -> None:
        """注册 Trade 处理器。"""
        self._trade_handlers.append(handler)

    def on_kline(self, handler: KlineHandler) -> None:
        """注册 Kline 处理器。"""
        self._kline_handlers.append(handler)

    def on_any(self, handler: AnyFeedHandler) -> None:
        """注册全量行情处理器(所有类型都会触发)。"""
        self._any_handlers.append(handler)

    # ---------------- 生命周期 ----------------

    async def start(self) -> None:
        """向总线注册分发处理器,启动消费。"""
        if self._started:
            return
        self._started = True
        await self._bus.subscribe(self._dispatch)

    async def _dispatch(self, feed: NormalizedFeed) -> None:
        """按消息类型分发到已注册的处理器(单处理器异常不影响其他)。"""
        # 全量处理器优先
        for handler in list(self._any_handlers):
            await self._call(handler, feed)
        # 按类型分发
        if isinstance(feed, Ticker):
            for handler in list(self._ticker_handlers):
                await self._call(handler, feed)
        elif isinstance(feed, OrderBook):
            for handler in list(self._book_handlers):
                await self._call(handler, feed)
        elif isinstance(feed, Trade):
            for handler in list(self._trade_handlers):
                await self._call(handler, feed)
        elif isinstance(feed, Kline):
            for handler in list(self._kline_handlers):
                await self._call(handler, feed)

    async def _call(self, handler: Callable[..., object], feed: object) -> None:
        """安全调用处理器(同步/异步均可),异常隔离。"""
        try:
            result = handler(feed)  # type: ignore[arg-type]
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[consumer] 处理器 %s 异常: %s",
                getattr(handler, "__name__", handler),
                exc,
            )
