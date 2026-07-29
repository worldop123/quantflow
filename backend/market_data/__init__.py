"""行情数据模块:交易所行情采集、归一化、总线发布订阅、健康监控、REST 兜底。

主要组件:
- MarketDataSubscriber:CCXT 双模式(WebSocket 优先 / REST 兜底)行情订阅器。
- MarketDataBus:Kafka / Redis Streams 行情总线,热数据缓存 + Kline 落 TimescaleDB。
- MarketDataConsumer:按类型分发行情到下游处理器(AI 决策 / 风控 / 前端 WS)。
- MarketDataHealthMonitor:行情新鲜度监控 + Prometheus 指标 + stale 告警。
- RestFallbackPoller:WebSocket 不可用时的 REST 轮询兜底。
- 归一化数据结构:Ticker / OrderBook / OrderBookLevel / Trade / Kline / NormalizedFeed。
"""

from market_data.bus import MarketDataBus
from market_data.consumer import MarketDataConsumer
from market_data.health import MarketDataHealthMonitor
from market_data.normalizer import (
    Kline,
    NormalizedFeed,
    OrderBook,
    OrderBookLevel,
    Ticker,
    Trade,
    deserialize,
    normalize_kline,
    normalize_order_book,
    normalize_ticker,
    normalize_trade,
    serialize,
)
from market_data.rest_fallback import RestFallbackPoller
from market_data.subscriber import MarketDataSubscriber

__all__ = [
    "MarketDataBus",
    "MarketDataConsumer",
    "MarketDataHealthMonitor",
    "MarketDataSubscriber",
    "RestFallbackPoller",
    "Ticker",
    "OrderBook",
    "OrderBookLevel",
    "Trade",
    "Kline",
    "NormalizedFeed",
    "serialize",
    "deserialize",
    "normalize_ticker",
    "normalize_order_book",
    "normalize_trade",
    "normalize_kline",
]
