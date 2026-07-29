"""行情数据源插件。

包装 ``market_data.subscriber.MarketDataSubscriber`` 与 ``market_data.bus.MarketDataBus``,
以 ``DataSourcePlugin`` 接口对外暴露:

- 实时流:通过 ``MarketDataBus.subscribe`` 注册处理器消费归一化行情;
- 历史拉取:``fetch_data`` 从 Redis 热缓存(ticker / order_book,TTL 60s)或
  TimescaleDB(K 线)读取,不直接调用交易所 REST(避免重复限流)。

设计要点:
- 不修改 market_data 核心逻辑,仅做适配;
- ``initialize`` 接收 exchanges / symbols / timeframes 配置并创建 subscriber;
- ``start`` 启动行情总线 + subscriber;``stop`` 反向释放;
- ``fetch_data`` 为通用拉取接口,``params.type`` 决定返回 ticker / order_book / kline。
"""

from __future__ import annotations

import logging
from typing import Any

from common.redis_client import get_redis
from plugins.base import DataSourcePlugin, PluginMetadata, PluginState, PluginType

logger = logging.getLogger(__name__)


class MarketDataSourcePlugin(DataSourcePlugin):
    """行情数据源插件。

    通过 ``MarketDataBus`` 订阅实时行情,通过 ``fetch_data`` 拉取历史 / 快照。
    一个插件实例管理一组 exchanges × symbols × timeframes 的订阅。
    """

    metadata = PluginMetadata(
        name="market_data_source",
        version="0.1.0",
        type=PluginType.data_source,
        description="行情数据源:实时订阅 + 历史 / 快照拉取",
        author="cc",
        dependencies=["ccxt_connector"],
        config_schema={
            "type": "object",
            "properties": {
                "exchanges": {"type": "array", "items": {"type": "string"}},
                "symbols": {"type": "array", "items": {"type": "string"}},
                "timeframes": {"type": "array", "items": {"type": "string"}},
                "poll_interval_sec": {"type": "number", "default": 1.0},
            },
            "required": ["exchanges", "symbols"],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._bus: Any = None  # MarketDataBus
        self._subscriber: Any = None  # MarketDataSubscriber
        self._redis = get_redis()
        # 订阅配置(initialize 注入)
        self._exchanges: list[str] = []
        self._symbols: list[str] = []
        self._timeframes: list[str] = []

    # ---- 生命周期 ----

    async def initialize(self, config: dict[str, Any]) -> None:
        """初始化:解析配置,创建行情总线与订阅器(不启动)。

        2026-07-26 修复:``main.py`` 调 ``load_all()`` 未传 configs,导致
        exchanges/symbols 为空,subscriber 空转不采集。现从 settings 兜底。
        """
        self._config = dict(config)
        # 配置为空时从 settings 兜底(与 RestFallbackPoller/AllTickersPoller 一致)
        from common.config import settings
        self._exchanges = list(
            config.get("exchanges") or getattr(settings, "market_data_default_exchanges", [])
        )
        self._symbols = list(
            config.get("symbols") or getattr(settings, "market_data_default_symbols", [])
        )
        self._timeframes = list(
            config.get("timeframes") or getattr(settings, "market_data_default_timeframes", ["1m", "5m", "1h"])
        )

        # 惰性导入避免循环依赖
        from market_data.bus import MarketDataBus
        from market_data.subscriber import MarketDataSubscriber

        self._bus = MarketDataBus()
        self._subscriber = MarketDataSubscriber(
            exchanges=self._exchanges,
            symbols=self._symbols,
            timeframes=self._timeframes,
            bus=self._bus,
            poll_interval_sec=config.get("poll_interval_sec"),
        )

    async def start(self) -> None:
        """启动行情总线与订阅器,进入数据采集态。"""
        if self._bus is None or self._subscriber is None:
            raise RuntimeError("MarketDataSourcePlugin 未初始化")
        await self._bus.start()
        await self._subscriber.start()
        self._set_state(PluginState.running)
        logger.info(
            "MarketDataSourcePlugin 已启动: exchanges=%s symbols=%s timeframes=%s",
            self._exchanges,
            self._symbols,
            self._timeframes,
        )

    async def stop(self) -> None:
        """停止订阅器与总线,释放资源。"""
        if self._subscriber is not None:
            try:
                await self._subscriber.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("停止 MarketDataSubscriber 异常: %s", exc)
        if self._bus is not None:
            try:
                await self._bus.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("停止 MarketDataBus 异常: %s", exc)
        self._set_state(PluginState.stopped)

    async def health_check(self) -> bool:
        """健康检查:总线与订阅器均存在即视为可用。

        细粒度健康度(数据新鲜度 / 重连次数)由 market_data.health 模块维护,
        调用方可通过 ``subscriber.reconnect_count`` 等接口进一步诊断。
        """
        return self._bus is not None and self._subscriber is not None

    # ---- 数据访问 ----

    @property
    def bus(self) -> Any:
        """暴露底层行情总线,供调用方注册实时行情处理器。"""
        return self._bus

    @property
    def subscriber(self) -> Any:
        """暴露底层订阅器,供调用方查询重连次数 / 运行模式等。"""
        return self._subscriber

    async def fetch_data(self, params: dict[str, Any]) -> dict[str, Any]:
        """按参数拉取行情快照 / 历史。

        params:
            - type: "ticker" | "order_book" | "kline"(必填);
            - exchange: 交易所 id(必填);
            - symbol: 交易对(必填);
            - timeframe: K 线周期(type=kline 时必填);
            - limit: K 线数量(type=kline 时可选,默认 100)。

        Returns:
            归一化字典:
            - ticker / order_book: 从 Redis 热缓存反序列化(``model_dump()``);
            - kline: {"candles": [[open_time, o, h, l, c, v], ...]}。
        """
        data_type = params.get("type")
        exchange = params.get("exchange")
        symbol = params.get("symbol")
        if not data_type or not exchange or not symbol:
            return {"error": "缺少必要参数 type / exchange / symbol"}

        if data_type in ("ticker", "order_book"):
            return await self._fetch_hot(data_type, exchange, symbol)
        if data_type == "kline":
            timeframe = params.get("timeframe", "1m")
            limit = int(params.get("limit", 100))
            return await self._fetch_klines(exchange, symbol, timeframe, limit)
        return {"error": f"未知的数据类型: {data_type}"}

    async def _fetch_hot(self, kind: str, exchange: str, symbol: str) -> dict[str, Any]:
        """从 Redis 热缓存读取最新 ticker / order_book。"""
        key = f"{kind}:{exchange}:{symbol}"
        try:
            raw = await self._redis.get(key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取热缓存失败 key=%s: %s", key, exc)
            return {"error": "读取热缓存失败,请稍后重试"}
        if raw is None:
            return {"error": "无热缓存数据(可能未订阅或已过期)"}
        import json

        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return {"raw": raw}

    async def _fetch_klines(
        self, exchange: str, symbol: str, timeframe: str, limit: int
    ) -> dict[str, Any]:
        """从 TimescaleDB 拉取 K 线历史(按 open_time 倒序,取最近 limit 条)。

        2026-07-26 修复:原实现读 ``KlineRecord``(kline_records 表),但
        ``MarketDataBus._persist_kline`` 写的是 ``Kline``(klines 表),
        导致永远读到空表。改为读 ``Kline`` 与写入侧对齐。
        """
        from sqlalchemy import select

        from common.db import AsyncSessionLocal
        from common.models import Kline as KlineORM

        try:
            async with AsyncSessionLocal() as session:
                stmt = (
                    select(KlineORM)
                    .where(
                        KlineORM.exchange == exchange,
                        KlineORM.symbol == symbol,
                        KlineORM.timeframe == timeframe,
                    )
                    .order_by(KlineORM.open_time.desc())
                    .limit(limit)
                )
                result = await session.execute(stmt)
                rows = result.scalars().all()
        except Exception as exc:  # noqa: BLE001
            logger.warning("拉取 K 线失败 %s %s %s: %s", exchange, symbol, timeframe, exc)
            return {"error": "拉取 K 线失败,请稍后重试"}

        # 倒序转正序(便于下游计算指标)
        # Kline.open_time 是 DateTime,转为毫秒时间戳(与 ccxt ohlcv 格式一致)
        candles: list[list] = []
        for r in reversed(rows):
            ts = r.open_time
            if hasattr(ts, "timestamp"):
                ts = int(ts.timestamp() * 1000)
            candles.append([ts, r.open, r.high, r.low, r.close, r.volume])
        return {
            "exchange": exchange,
            "symbol": symbol,
            "timeframe": timeframe,
            "candles": candles,
        }


__all__ = ["MarketDataSourcePlugin"]
