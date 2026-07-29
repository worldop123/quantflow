"""行情总线:Kafka / Redis Streams 双后端发布订阅。

职责:
- publish: 序列化 JSON 发布到总线,同时缓存热数据(ticker/order_book)到 Redis(TTL 60s),
  Kline 写入 TimescaleDB(kline_records hypertable,upsert 去重)。
- subscribe: 注册行情处理器,后台消费循环从总线读取消息并反序列化后分发。

后端选择由配置 `MARKET_DATA_BUS=kafka|redis` 控制,默认 redis(开发简单)。
Kafka 依赖 aiokafka(可选,仅 backend=kafka 时需要);缺失时 publish 自动降级到 Redis Stream。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, cast

from common.config import settings
from common.db import AsyncSessionLocal
from common.latency import STAGE_MARKET_RECEIVE, monitor
from common.redis_client import get_redis
from market_data.normalizer import (
    Kline,
    NormalizedFeed,
    OrderBook,
    Ticker,
    deserialize,
    serialize,
)

logger = logging.getLogger(__name__)

KAFKA_TOPIC = "market_data"
REDIS_STREAM = "market_data"
# Stream 长度上限(近似裁剪):2026-07-29 根因修复。
# 此前 xadd 不带 MAXLEN,binance+okx 全币种高频 publish 使 stream 无限增长,
# Redis 内存撑到 maxmemory(2G)后所有写超时 → 事件循环被重试风暴阻塞 →
# 登录/健康检查全部超时(系统瘫痪实测根因)。消费循环是毫秒级实时消费,
# stream 只是过路缓冲,保留最近 1 万条绰绰有余;approximate=True 按节点粗裁,
# 不阻塞写路径。
REDIS_STREAM_MAXLEN = 10_000
# 热数据缓存 TTL(秒)
HOT_CACHE_TTL_SEC = 60
# 行情 pub/sub 频道前缀(供前端 WS 订阅 market.{exchange}.{symbol}.{suffix})
# Kline suffix=timeframe / Ticker suffix=ticker / OrderBook suffix=book / Trade suffix=trade
MARKET_PUBSUB_PREFIX = "market"

# 行情处理器类型:同步或异步均可
FeedHandler = Callable[[NormalizedFeed], Awaitable[None] | None]


class MarketDataBus:
    """行情发布订阅总线(Kafka / Redis Streams)。"""

    def __init__(self, backend: str | None = None) -> None:
        self.backend = backend or settings.market_data_bus
        self._handlers: list[FeedHandler] = []
        self._producer: Any = None  # aiokafka AIOKafkaProducer
        self._consumer_task: asyncio.Task[None] | None = None
        self._running = False
        self._redis = get_redis()
        # 2026-07-26 CLEAN-12:此前 ``asyncio.create_task`` 不保存引用,CPython 的
        # asyncio 实现仅在 task 的 done 回调里持有弱引用,若事件循环在 task 完成前
        # 进行 GC(高频 publish 时极易发生),task 会被回收 → "Task was destroyed but
        # it is pending!" 警告 + Kline 持久化静默丢失 → 行情数据缺口。
        # 此处用 set 持强引用 + done 回调自动 discard,保证 task 不被 GC。
        self._bg_tasks: set[asyncio.Task[None]] = set()
        # 2026-07-28(3role-e2e):Kline 持久化并发上限信号量。
        # binance 1391 币对 × 4 周期同刻 publish 会瞬时 spawn 上千个 _persist_kline
        # 后台任务,每个任务独占一条 DB 连接 → 主池(20+30)被打满,HTTP 请求排队
        # 15s 超时 → /external-data、/ai 等页面 500(实测 e2e 三连 500 根因)。
        # 信号量限制同时持有 DB 连接的持久化任务数,超出排队等待(任务本身仍在
        # _bg_tasks 中,不丢数据),让主池始终有余量服务 HTTP。
        self._persist_sem = asyncio.Semaphore(8)

    # ---------------- 生命周期 ----------------

    async def start(self) -> None:
        """初始化后端(生产者)并启动消费循环。"""
        if self._running:
            return
        self._running = True
        if self.backend == "kafka":
            await self._start_kafka_producer()
        self._consumer_task = asyncio.create_task(self._consume_loop(), name="md-bus-consume")
        logger.info("[bus] 行情总线已启动,后端=%s", self.backend)

    async def stop(self) -> None:
        """关闭后端连接与消费循环。

        2026-07-26 CLEAN-12:``stop`` 时必须先等待所有 fire-and-forget 后台任务
        (Kline 持久化)完成,避免在容器重启 / 热更新时丢失正在写入的 Kline。
        超时 5s 兜底,防止某条 Kline 落库卡死导致整个 bus.stop 阻塞。
        """
        self._running = False
        if self._consumer_task is not None:
            self._consumer_task.cancel()
            await asyncio.gather(self._consumer_task, return_exceptions=True)
            self._consumer_task = None
        # CLEAN-12:等待所有后台 Kline 持久化任务完成(超时 5s 兜底)
        if self._bg_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*self._bg_tasks, return_exceptions=True),
                    timeout=5.0,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "[bus] %d 个后台 Kline 持久化任务未在 5s 内完成,已强制结束",
                    len(self._bg_tasks),
                )
            self._bg_tasks.clear()
        if self._producer is not None:
            try:
                await self._producer.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[bus] 关闭 Kafka 生产者失败: %s", exc)
            self._producer = None
        logger.info("[bus] 行情总线已停止")

    async def _start_kafka_producer(self) -> None:
        """启动 Kafka 生产器(若 aiokafka 未安装则抛出明确错误)。"""
        try:
            from aiokafka import AIOKafkaProducer
        except ImportError as exc:
            raise RuntimeError(
                "backend=kafka 但未安装 aiokafka,请添加依赖 aiokafka>=0.11.0"
            ) from exc
        self._producer = AIOKafkaProducer(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            client_id=settings.kafka_client_id,
            value_serializer=lambda v: v.encode("utf-8"),
            key_serializer=lambda k: k.encode("utf-8") if k else None,
        )
        await self._producer.start()
        logger.info("[bus] Kafka 生产者已启动: %s", settings.kafka_bootstrap_servers)

    # ---------------- 发布 ----------------

    async def publish(self, feed: NormalizedFeed) -> None:
        """发布行情消息:缓存热数据 + Kline 落库 + 推送到总线。

        优化:
        - 延迟监控改为采样(每 100 次记一次,避免 hot path 日志风暴阻塞事件循环);
        - Redis 后端用单次 pipeline 合并热数据 SET + Stream XADD,减少 RTT;
        - Kline 落库改为 fire-and-forget 后台任务,不阻塞发布主链路。

        2026-07-26 STAB(solo-017):原实现用 ``async with monitor.track(
        STAGE_MARKET_RECEIVE)`` 包裹整个 publish,每条 ticker 都触发
        ``logger.warning``(超阈值 200ms 时),binance+okx 4000+ 币种 × 多 type
        每秒上百条日志,同步写 stderr 阻塞事件循环 → /health 30s 才响应 →
        前端"加载卡死"+"数据显示不出来"。改为采样 + 缩小监控范围到 pipe.execute。
        """
        payload = serialize(feed)
        # 1) 热数据缓存 + 总线推送(后端为 redis 时合并 pipeline)
        if self.backend == "kafka" and self._producer is not None:
            # Kafka 路径:缓存与发布分别执行
            await self._cache_hot(feed)
            await self._emit(payload, feed)
        else:
            # Redis 路径:合并热数据 SET + Stream XADD 为单次 pipeline
            # 采样延迟监控(每 N 次记一次,避免日志风暴)
            self._publish_count = (getattr(self, "_publish_count", 0) + 1) % 100
            if self._publish_count == 0:
                _t0 = time.perf_counter()
                await self._emit_redis_pipeline(feed, payload)
                monitor.observe(STAGE_MARKET_RECEIVE, time.perf_counter() - _t0)
            else:
                await self._emit_redis_pipeline(feed, payload)
        # 2) Kline 落库:fire-and-forget 后台任务,不阻塞发布
        # 2026-07-26 CLEAN-12:必须经 ``_spawn_background`` 持强引用到 ``_bg_tasks``,
        # 否则 asyncio.create_task 的弱引用会被 GC 回收(Kline 持久化静默丢失)。
        if feed.type == "kline":
            self._spawn_background(
                self._persist_kline(cast(Kline, feed)),
                name="md-bus-persist-kline",
            )

    def _spawn_background(self, coro: Awaitable[None], *, name: str) -> None:
        """安全创建 fire-and-forget 后台任务。

        2026-07-26 CLEAN-12:用 ``_bg_tasks`` set 持强引用,done 回调自动 discard,
        避免 CPython asyncio 弱引用 GC 导致的 task 静默丢失。异常在 ``_persist_kline``
        内部已捕获,此处兜底记录避免异常向上泄漏到事件循环默认 exception handler。
        """
        task = asyncio.create_task(coro, name=name)  # type: ignore[arg-type]
        self._bg_tasks.add(task)

        def _on_done(t: asyncio.Task[None]) -> None:
            self._bg_tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                logger.error(
                    "[bus] 后台任务 %s 异常退出: %s", name, exc, exc_info=exc
                )

        task.add_done_callback(_on_done)

    async def _emit_redis_pipeline(self, feed: NormalizedFeed, payload: str) -> None:
        """Redis 后端:用单次 pipeline 合并热数据缓存与 Stream 发布,降低 RTT。

        pipeline 失败时回退为分别执行(保持原容错语义)。

        QF-P0-1:新增 pub/sub 发布,前端 /ws 订阅 ``market.{exchange}.{symbol}.{suffix}``
        频道接收实时行情(Kline/Ticker/OrderBook/Trade)。
        """
        try:
            pipe = self._redis.pipeline(transaction=False)
            # 热数据缓存(Ticker / OrderBook,TTL 60s)
            if isinstance(feed, Ticker):
                pipe.set(
                    f"ticker:{feed.exchange}:{feed.symbol}",
                    feed.model_dump_json(),
                    ex=HOT_CACHE_TTL_SEC,
                )
            elif isinstance(feed, OrderBook):
                pipe.set(
                    f"book:{feed.exchange}:{feed.symbol}",
                    feed.model_dump_json(),
                    ex=HOT_CACHE_TTL_SEC,
                )
            # Stream 发布(后端消费循环用);MAXLEN 近似裁剪防内存无限增长
            pipe.xadd(REDIS_STREAM, {"data": payload}, maxlen=REDIS_STREAM_MAXLEN, approximate=True)
            # QF-P0-1:pub/sub 发布(前端 WS 实时订阅用)
            pipe.publish(self._pubsub_channel(feed), payload)
            await pipe.execute()
        except Exception as exc:  # noqa: BLE001 - pipeline 失败回退分别执行
            logger.debug("[bus] Redis pipeline 失败,回退分别执行: %s", exc)
            await self._cache_hot(feed)
            await self._emit(payload, feed)
            # pub/sub 也单独重试(不阻塞主链路)
            try:
                await self._redis.publish(self._pubsub_channel(feed), payload)
            except Exception as exc2:  # noqa: BLE001
                logger.debug("[bus] pub/sub 发布失败: %s", exc2)

    @staticmethod
    def _pubsub_channel(feed: NormalizedFeed) -> str:
        """生成 pub/sub 频道名:``market.{exchange}.{symbol}.{suffix}``。

        前端按此格式订阅,例如 ``market.binance.BTC/USDT.15m``。
        """
        # exchange 统一小写(与后端 exchange_id 一致,如 binance/okx/bybit)
        exch = (feed.exchange or "").lower()
        sym = feed.symbol or ""
        # Kline suffix=timeframe / Ticker suffix=ticker / OrderBook suffix=book / Trade suffix=trade
        if isinstance(feed, Kline):
            suffix = feed.timeframe
        elif isinstance(feed, Ticker):
            suffix = "ticker"
        elif isinstance(feed, OrderBook):
            suffix = "book"
        else:
            suffix = "trade"
        return f"{MARKET_PUBSUB_PREFIX}.{exch}.{sym}.{suffix}"

    async def _emit(self, payload: str, feed: NormalizedFeed) -> None:
        """将消息推送到总线(Kafka 失败自动降级 Redis Stream)。"""
        if self.backend == "kafka" and self._producer is not None:
            try:
                await self._producer.send_and_wait(
                    KAFKA_TOPIC,
                    value=payload,
                    key=f"{feed.exchange}:{feed.symbol}",
                )
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("[bus] Kafka 发布失败,降级 Redis Stream: %s", exc)
        try:
            await self._redis.xadd(
                REDIS_STREAM, {"data": payload},
                maxlen=REDIS_STREAM_MAXLEN, approximate=True,
            )
        except Exception as exc:  # noqa: BLE001
            # 2026-07-26 CLEAN-13:Redis 连接池满 / 服务端不可达时,xadd 会瞬时
            # 失败上千次(每条 ticker 一次),把 stderr/log 文件写爆并阻塞事件循环。
            # 改为采样:仅每 100 次记一次 ERROR,且首条记完整 traceback 供排查。
            self._emit_err_count = (getattr(self, "_emit_err_count", 0) + 1) % 100
            if self._emit_err_count == 1:
                logger.error("[bus] Redis Stream 发布失败(采样 1/100): %s", exc)
            elif self._emit_err_count == 0:
                logger.error("[bus] Redis Stream 发布持续失败(已采样 100 次,静默)")

    async def _cache_hot(self, feed: NormalizedFeed) -> None:
        """缓存最新 ticker/order_book 到 Redis(TTL 60s)。"""
        try:
            if isinstance(feed, Ticker):
                key = f"ticker:{feed.exchange}:{feed.symbol}"
                await self._redis.set(key, feed.model_dump_json(), ex=HOT_CACHE_TTL_SEC)
            elif isinstance(feed, OrderBook):
                key = f"book:{feed.exchange}:{feed.symbol}"
                await self._redis.set(key, feed.model_dump_json(), ex=HOT_CACHE_TTL_SEC)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[bus] 热数据缓存失败(%s): %s", type(feed).__name__, exc)

    async def _persist_kline(self, feed: Kline) -> None:
        """持久化 K线到 PostgreSQL(upsert,重试 3 次)。

        失败入死信队列(Redis list),后续补偿处理。
        """
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from common.models import Kline as KlineORM

        open_time = (
            datetime.fromtimestamp(feed.open_time / 1000, tz=timezone.utc)
            if feed.open_time
            else datetime.now(tz=timezone.utc)
        )
        close_time = (
            datetime.fromtimestamp(feed.close_time / 1000, tz=timezone.utc)
            if feed.close_time
            else None
        )

        stmt = pg_insert(KlineORM).values(
            exchange=feed.exchange,
            symbol=feed.symbol,
            timeframe=feed.timeframe,
            open_time=open_time,
            open=feed.open,
            high=feed.high,
            low=feed.low,
            close=feed.close,
            volume=feed.volume,
            close_time=close_time,
        )
        stmt = stmt.on_conflict_do_update(
            constraint="uq_kline_exch_sym_tf_time",
            set_={
                "open": stmt.excluded.open,
                "high": stmt.excluded.high,
                "low": stmt.excluded.low,
                "close": stmt.excluded.close,
                "volume": stmt.excluded.volume,
            },
        )

        kline_data = {
            "exchange": feed.exchange,
            "symbol": feed.symbol,
            "timeframe": feed.timeframe,
            "open_time": feed.open_time,
            "open": feed.open,
            "high": feed.high,
            "low": feed.low,
            "close": feed.close,
            "volume": feed.volume,
            "close_time": feed.close_time,
        }

        for attempt in range(3):
            try:
                # 2026-07-28(3role-e2e):信号量限制并发持久化,防瞬时上千任务打满
                # DB 主池导致 HTTP 请求 500(详见 __init__ 注释)。
                async with self._persist_sem:
                    async with AsyncSessionLocal() as session:
                        await session.execute(stmt)
                        await session.commit()
                return
            except Exception as exc:  # noqa: BLE001
                if attempt == 2:
                    logger.warning(
                        "[bus] Kline 落库失败(%s %s %s)入死信队列: %s",
                        feed.exchange, feed.symbol, feed.timeframe, exc,
                    )
                    try:
                        await self._redis.rpush(
                            "dead:kline_persist",
                            json.dumps(kline_data),
                        )
                    except Exception:  # noqa: BLE001
                        pass
                await asyncio.sleep(0.5 * (attempt + 1))

    # ---------------- 订阅 ----------------

    async def subscribe(self, handler: FeedHandler) -> None:
        """注册行情处理器(同步或异步均可)。"""
        self._handlers.append(handler)

    async def _consume_loop(self) -> None:
        """消费总线消息并分发给已注册的处理器。

        无订阅者时空转等待;支持运行期动态新增处理器。
        """
        kafka_consumer: Any = None
        if self.backend == "kafka":
            kafka_consumer = await self._start_kafka_consumer()
        last_id = "$"  # Redis Stream:仅读取启动后的新消息
        try:
            while self._running:
                if not self._handlers:
                    await asyncio.sleep(1.0)
                    continue
                if self.backend == "kafka" and kafka_consumer is not None:
                    await self._consume_kafka_batch(kafka_consumer)
                else:
                    last_id = await self._consume_redis_batch(last_id)
        finally:
            if kafka_consumer is not None:
                try:
                    await kafka_consumer.stop()
                except Exception:  # noqa: BLE001
                    pass

    async def _start_kafka_consumer(self) -> Any:
        """启动 Kafka 消费者(若 aiokafka 未安装则降级为 None,后续走 Redis)。"""
        try:
            from aiokafka import AIOKafkaConsumer
        except ImportError:
            logger.warning("[bus] aiokafka 未安装,Kafka 消费降级为 Redis Stream")
            return None
        consumer = AIOKafkaConsumer(
            KAFKA_TOPIC,
            bootstrap_servers=settings.kafka_bootstrap_servers,
            group_id=settings.kafka_consumer_group,
            client_id=settings.kafka_client_id,
            auto_offset_reset="latest",
            value_deserializer=lambda v: v.decode("utf-8") if v else "",
        )
        await consumer.start()
        logger.info("[bus] Kafka 消费者已启动,group=%s", settings.kafka_consumer_group)
        return consumer

    async def _consume_kafka_batch(self, consumer: Any) -> None:
        """从 Kafka 拉取一批消息并分发。"""
        try:
            batch = await consumer.getmany(timeout_ms=2000)
            if not batch:
                return
            for _tp, messages in batch.items():
                for msg in messages:
                    if msg.value:
                        await self._dispatch(msg.value)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[bus] Kafka 消费异常: %s", exc)
            await asyncio.sleep(1.0)

    async def _consume_redis_batch(self, last_id: str) -> str:
        """从 Redis Stream 拉取一批消息并分发,返回新的 last_id。"""
        try:
            resp = await self._redis.xread({REDIS_STREAM: last_id}, count=100, block=2000)
            if not resp:
                return last_id
            for _stream, messages in resp:
                for msg_id, fields in messages:
                    last_id = msg_id
                    data = fields.get("data")
                    if data:
                        await self._dispatch(data)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[bus] Redis Stream 消费异常: %s", exc)
            await asyncio.sleep(1.0)
        return last_id

    async def _dispatch(self, payload: str) -> None:
        """反序列化并分发到所有处理器(单处理器异常不影响其他)。"""
        try:
            feed = deserialize(payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[bus] 行情消息反序列化失败: %s", exc)
            return
        for handler in list(self._handlers):
            try:
                result = handler(feed)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[bus] 处理器 %s 异常: %s",
                    getattr(handler, "__name__", handler),
                    exc,
                )
