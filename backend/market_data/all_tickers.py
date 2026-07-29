"""全币种实时行情快照采集器(2026-07-25 集成)。

**核心思路**:`fetch_tickers()`(复数)一次 API 调用返回某交易所**全部**交易对的
ticker 数据(binance ~3000+ 个,okx ~1000+ 个),远比逐币种 `fetch_ticker(symbol)`
高效(后者 N 次 API 调用会触发限频)。

**职责**:
1. 周期性(默认 30s)对每个主网交易所调用 ``fetch_tickers()``;
2. 归一化每个 ticker 并发布到 ``MarketDataBus``(供 Redis 热缓存 + 下游订阅);
3. 批量 upsert 到 ``ticker_snapshots`` 表(持久化,供热力图/市场页/首页读取);
4. 单交易所失败不影响其他;连接异常自愈重连。

**不依赖租户 API Key**:用裸 ``ccxt.async_support`` 实例拉公开行情(无需鉴权)。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import ccxt.async_support as ccxt_async
from sqlalchemy.dialects.postgresql import insert as pg_insert

from common.ccxt_proxy import apply_proxy
from common.config import settings
from common.db import AsyncSessionLocal
from common.models import TickerSnapshot
from market_data.rest_fallback import (
    NET_COOLDOWN_SEC,
    NET_FAIL_THRESHOLD,
    _is_network_error,
)
# 2026-07-27 优化:复用 scanner 包的 USDT 报价白名单过滤。
# scanner/__init__.py 为纯函数无子模块导入,此处 import 不会引入循环依赖。
# 过滤后 binance 处理量从 4385 降至 ~1500 个 USDT ticker,单轮采集从 ~3min 降至 ~1min。
from scanner import is_allowed_quote

if TYPE_CHECKING:
    from market_data.bus import MarketDataBus

logger = logging.getLogger(__name__)

# 2026-07-25 修复:全币种 publish 并发上限。
# 此前对 binance ~3000+ 个 ticker 串行 await bus.publish,每次走 Redis pipeline,
# 虽不阻塞事件循环但会排空其它协程调度槽位,叠加 RestFallbackPoller 120 fan-out 时
# 显著放大延迟。现用 Semaphore 限并发 + fire-and-forget,让出事件循环。
# 2026-07-26 STAB(solo-017 S-9):从 20 降到 5,配合 redis_client.py 的
# max_connections=50 连接池上限,避免 4000+ ticker publish 瞬时打开过多 Redis 连接
# 触发 "Too many connections" → /heatmap 500 + /health 超时。5 并发足以让 publish
# 流水线化(单 publish 走 pipeline 不阻塞事件循环),同时为 WS pubsub / 缓存读写
# 预留充足连接配额。
# 2026-07-27 优化:从 5 提升到 10。配合下方 USDT 报价过滤,binance 处理量从
# 4385 降至 ~1500 个 ticker,10 并发仍在 Redis 连接池(50)安全范围内,
# 单轮采集时间从 ~3min 降至 ~1min。
_PUBLISH_CONCURRENCY = 10

# 2026-07-27(solo-006 W1-3):行情持久化重试缓冲。
# 背景:DB 连接池耗尽事故中 _persist_batch 整批失败仅 warning 即丢弃,每 30s 一轮的
# 全币种快照(3000+ 行)在故障窗口内全部丢失,热力图/市场页数据断层。
# 设计:失败批次 JSON 序列化推入 Redis list(重启不丢,容量上限 100 块防爆内存),
# 后续每轮采集成功后先冲刷缓冲(rpop 取出重试,成功移除/失败放回 attempts+1),
# 超过 10 次(≈5 分钟)入死信 + error 告警。stale 数据通过 ON CONFLICT WHERE
# 条件(excluded.updated_at 更新才覆盖)避免旧快照覆盖新数据。
_PERSIST_BUFFER_KEY = "market:ticker_persist_buffer"
_PERSIST_BUFFER_DEAD_KEY = "market:ticker_persist_buffer:dead"
_PERSIST_BUFFER_MAX_ENTRIES = 100
_PERSIST_BUFFER_MAX_ATTEMPTS = 10
_PERSIST_FLUSH_PER_CYCLE = 5


class AllTickersPoller:
    """全币种 ticker 快照采集器。

    对每个交易所起一个独立 task,周期调 ``fetch_tickers()`` 拉全所全币对,
    发布到 bus + 批量 upsert 到 DB。
    """

    def __init__(
        self,
        exchanges: list[str] | None = None,
        bus: "MarketDataBus | None" = None,
        poll_interval_sec: float | None = None,
    ) -> None:
        self._exchange_ids = list(
            exchanges or settings.market_data_default_exchanges
        )
        self._bus = bus
        self._poll_interval = (
            poll_interval_sec or settings.market_data_all_tickers_interval_sec
        )
        self._exchanges: dict[str, Any] = {}
        # 2026-07-27:合约(swap)行情接入(用户要求实盘合约交易)。
        # 此前只拉现货 ticker(ccxt 默认 defaultType=spot),合约交易员
        # (BTC/USDT:USDT)拿不到最新价 → scanner 无合约机会 → 合约 ALL
        # 交易员卡死不决策。现在为每个交易所额外维护 swap 实例,拉合约
        # ticker 并 merge 到同一批次(symbol 自带 ":" 后缀,与现货天然区分)。
        self._swap_exchanges: dict[str, Any] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._running = False
        # 2026-07-26 STAB-续3:按交易所维度的网络熔断状态(与 RestFallbackPoller 同款)。
        # key = exchange_id;value = (连续失败次数, 熔断到期 monotonic 时间戳, 0|1)。
        self._net_fails: dict[str, tuple[int, float, int]] = {}
        # 2026-07-26 CLEAN-16:ticker 归一化失败采样计数(避免 3000+ ticker 刷屏)。
        self._normalize_fail_count: int = 0

    # ---------------- 网络熔断 ----------------

    def _is_net_tripped(self, exchange_id: str) -> bool:
        """检查该交易所是否处于网络熔断窗口内。"""
        state = self._net_fails.get(exchange_id)
        if state is None:
            return False
        _fails, cooldown_until, circuit = state
        if circuit == 1:
            if time.monotonic() < cooldown_until:
                return True
            self._net_fails.pop(exchange_id, None)
        return False

    def _record_net_failure(self, exchange_id: str, detail: str) -> None:
        """记录一次网络失败,达到阈值后熔断该交易所 NET_COOLDOWN_SEC 秒。

        已熔断状态下的后续失败仅静默更新计数,不重复记日志。
        """
        prev = self._net_fails.get(exchange_id)
        already_tripped = prev is not None and prev[2] == 1
        fails = (prev[0] if prev else 0) + 1
        if fails >= NET_FAIL_THRESHOLD:
            cooldown_until = time.monotonic() + NET_COOLDOWN_SEC
            self._net_fails[exchange_id] = (fails, cooldown_until, 1)
            if not already_tripped:
                logger.warning(
                    "[all-tickers] %s 网络熔断:连续 %d 次失败,熔断 %.0f 秒。详情:%s",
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

    async def start(self) -> None:
        """启动各交易所的 ticker 采集 task。"""
        if self._running:
            return
        self._running = True
        for exchange_id in self._exchange_ids:
            cls = getattr(ccxt_async, exchange_id, None)
            if cls is None:
                logger.error("[all-tickers] 不支持的交易所: %s", exchange_id)
                continue
            try:
                # solo-019 S-7(2026-07-26):注入 VPN 代理(与 ConnectionManager /
                # RestFallbackPoller 同款 apply_proxy)。此前裸 ccxt 实例仅设
                # enableRateLimit 未走代理,国内本地开发直连 api.binance.com /
                # www.okx.com 全部 ExchangeNetworkError,热力图/K线/市场页无数据
                # (签名 API 因 ConnectionManager 已注入代理不受影响,仅公开行情 poller 受害)。
                config: dict[str, Any] = {"enableRateLimit": True, "timeout": 15000}
                await apply_proxy(config)
                inst = cls(config)
            except Exception as exc:  # noqa: BLE001
                logger.error("[all-tickers] 创建 %s 实例失败: %s", exchange_id, exc)
                continue
            self._exchanges[exchange_id] = inst
            # 2026-07-27:额外创建合约(swap)实例拉合约 ticker。
            # options.defaultType='swap' 让 fetch_tickers 返回永续合约 symbol(如 BTC/USDT:USDT),
            # 与现货 symbol(BTC/USDT)天然区分,worker 订阅按 symbol 精确匹配。
            # 2026-07-27 修复:defaultType 必须放在 options 字典里(ccxt 规范),
            # 此前放顶层导致 fetch_tickers 仍返回现货 ticker(ETH/BTC 等),
            # 合约 worker(BTC/USDT:USDT)永远拿不到最新价 → "无最新价" HOLD 死循环。
            swap_inst: Any | None = None
            try:
                swap_config: dict[str, Any] = {
                    "enableRateLimit": True,
                    "timeout": 15000,
                    "options": {"defaultType": "swap"},
                }
                await apply_proxy(swap_config)
                swap_inst = cls(swap_config)
                self._swap_exchanges[exchange_id] = swap_inst
            except Exception as exc:  # noqa: BLE001
                # swap 不支持不影响现货采集(合约交易员将回退"无最新价")
                logger.warning(
                    "[all-tickers] 创建 %s swap 实例失败(合约行情将不可用): %s",
                    exchange_id, exc,
                )
            task = asyncio.create_task(
                self._poll_loop(exchange_id, inst, swap_inst),
                name=f"all-tickers-{exchange_id}",
            )
            self._tasks.append(task)
        logger.info(
            "[all-tickers] 已启动 %d 个交易所的 ticker 快照采集(间隔 %.0fs)",
            len(self._exchanges),
            self._poll_interval,
        )

    async def stop(self) -> None:
        """停止所有采集 task 并关闭连接。"""
        self._running = False
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for exchange_id, inst in self._exchanges.items():
            try:
                await inst.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[all-tickers] 关闭 %s 连接失败: %s", exchange_id, exc
                )
        self._exchanges.clear()
        # 2026-07-27:关闭合约(swap)实例
        for exchange_id, inst in self._swap_exchanges.items():
            try:
                await inst.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[all-tickers] 关闭 %s swap 连接失败: %s", exchange_id, exc
                )
        self._swap_exchanges.clear()
        logger.info("[all-tickers] 已停止")

    async def _poll_loop(
        self, exchange_id: str, exchange: Any, swap_exchange: Any | None = None,
    ) -> None:
        """单交易所的 ticker 采集循环:fetch_tickers → publish → persist。

        2026-07-27:``swap_exchange`` 非空时,额外拉合约(swap)ticker 并 merge,
        让合约交易员(BTC/USDT:USDT)能拿到最新价 → scanner 产生合约机会 →
        合约 ALL 交易员被 dispatcher 触发决策。
        """
        # 启动时先等一小段,避免与 discover 并发
        await asyncio.sleep(5.0)
        while self._running:
            # 网络熔断检查:VPN 宕机等场景下跳过 fetch_tickers,避免重试拖垮连接池
            if self._is_net_tripped(exchange_id):
                await asyncio.sleep(self._poll_interval)
                continue
            try:
                # 2026-07-27 优化:现货与合约 fetch_tickers 并行化(此前串行,
                # binance spot ~2-3s + swap ~2-3s = 5-6s;并行后 ~3s)。
                # swap 失败不影响现货(return_exceptions=True 隔离)。
                if swap_exchange is not None:
                    spot_result, swap_result = await asyncio.gather(
                        exchange.fetch_tickers(),
                        swap_exchange.fetch_tickers(),
                        return_exceptions=True,
                    )
                    if isinstance(spot_result, Exception):
                        raise spot_result  # 现货失败为致命错误,走外层 except
                    raw_tickers = spot_result or {}
                    if not isinstance(swap_result, Exception) and swap_result:
                        swap_count = len(swap_result)
                        logger.info(
                            "[all-tickers] %s swap fetch: 返回 %d 个合约 ticker",
                            exchange_id, swap_count,
                        )
                        raw_tickers.update(swap_result)
                    elif isinstance(swap_result, Exception):
                        logger.warning(
                            "[all-tickers] %s 合约 ticker 拉取失败(不影响现货): %s",
                            exchange_id, swap_result,
                        )
                else:
                    raw_tickers = await exchange.fetch_tickers()

                # 2026-07-27 优化:仅保留 USDT 报价币对,过滤 EUR/USD/USDC/TRY/BTC 等。
                # binance 返回 4385 个 ticker(含 EUR/USDC/TRY/BTC 报价),但系统仅
                # 交易 USDT 对。此前对全部 4385 个 ticker 做 normalize + publish +
                # persist,单轮 3+ 分钟。过滤后仅 ~1500 个 USDT 对,处理时间降至 ~1min。
                pre_filter_count = len(raw_tickers)
                if pre_filter_count > 0:
                    raw_tickers = {
                        sym: raw
                        for sym, raw in raw_tickers.items()
                        if is_allowed_quote(sym)
                    }
                    filtered_count = pre_filter_count - len(raw_tickers)
                    if filtered_count > 0:
                        logger.debug(
                            "[all-tickers] %s: 过滤 %d 个非 USDT 报价币对(剩余 %d)",
                            exchange_id, filtered_count, len(raw_tickers),
                        )

                if not raw_tickers:
                    logger.debug("[all-tickers] %s 返回空", exchange_id)
                    await asyncio.sleep(self._poll_interval)
                    continue

                now = datetime.now(timezone.utc)
                batch: list[dict] = []
                publish_tasks: list[asyncio.Task[None]] = []
                sem = asyncio.Semaphore(_PUBLISH_CONCURRENCY)

                async def _publish_one(feed: Any) -> None:
                    async with sem:
                        try:
                            await self._bus.publish(feed)  # type: ignore[union-attr]
                        except Exception:  # noqa: BLE001
                            pass  # bus 发布失败不阻断持久化

                for symbol, raw in raw_tickers.items():
                    if not raw or not isinstance(raw, dict):
                        continue
                    last = raw.get("last") or raw.get("close") or 0
                    if not last:
                        continue
                    bid = raw.get("bid")
                    ask = raw.get("ask")
                    high = raw.get("high")
                    low = raw.get("low")
                    change_pct = (
                        raw.get("percentage")
                        if raw.get("percentage") is not None
                        else raw.get("changePercent")
                    )
                    vol = raw.get("baseVolume") or raw.get("volume")
                    quote_vol = raw.get("quoteVolume")

                    # 发布到 bus(供 Redis 热缓存 + 下游订阅)
                    # 2026-07-25 修复:从串行 await 改为 fire-and-forget + Semaphore,
                    # 避免对 3000+ ticker 串行 await 排空事件循环调度槽位。
                    if self._bus is not None:
                        try:
                            from market_data.normalizer import normalize_ticker

                            feed = normalize_ticker(exchange_id, symbol, raw)
                            publish_tasks.append(
                                asyncio.create_task(_publish_one(feed))
                            )
                        except Exception as exc:  # noqa: BLE001 - 2026-07-26 CLEAN-16:此前 except:pass 静默吞归一化异常,3000+ ticker 每 30s 轮询时即使 0.1% 失败率 = 3 ticker/cycle 静默丢失(6/min),前端热力图缺数据且无任何告警。改为采样 warning(首条 + 每 50 条)。
                            self._normalize_fail_count += 1
                            if self._normalize_fail_count == 1 or self._normalize_fail_count % 50 == 0:
                                logger.warning(
                                    "[all-tickers] ticker 归一化失败 %d 次(最近 symbol=%s exc=%s exchange=%s)",
                                    self._normalize_fail_count, symbol, exc, exchange_id,
                                )

                    batch.append(
                        {
                            "exchange": exchange_id,
                            "symbol": symbol,
                            "last_price": float(last),
                            "bid": float(bid) if bid is not None else None,
                            "ask": float(ask) if ask is not None else None,
                            "high_24h": float(high) if high is not None else None,
                            "low_24h": float(low) if low is not None else None,
                            "change_pct_24h": (
                                float(change_pct)
                                if change_pct is not None
                                else None
                            ),
                            "volume_24h": float(vol) if vol is not None else None,
                            "quote_volume_24h": (
                                float(quote_vol) if quote_vol is not None else None
                            ),
                            "updated_at": now,
                        }
                    )

                # 等所有 publish 完成(并发上限 _PUBLISH_CONCURRENCY)
                if publish_tasks:
                    await asyncio.gather(*publish_tasks, return_exceptions=True)
                published = len(publish_tasks)

                # 批量 upsert 到 DB(失败自动入 Redis 重试缓冲,见 W1-3)
                if batch:
                    await self._persist_batch(batch)
                # 冲刷持久化缓冲:上一轮失败的批次在本轮重试(每轮最多 5 块)
                await self._flush_persist_buffer()

                logger.info(
                    "[all-tickers] %s: 拉取 %d 币对,publish %d,持久化 %d",
                    exchange_id,
                    len(raw_tickers),
                    published,
                    len(batch),
                )
                self._record_net_success(exchange_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if _is_network_error(exc):
                    self._record_net_failure(exchange_id, str(exc))
                logger.warning(
                    "[all-tickers] %s 采集失败: %s", exchange_id, exc
                )
            await asyncio.sleep(self._poll_interval)

    async def _persist_batch(self, batch: list[dict]) -> bool:
        """批量 upsert ticker 快照到 DB(PostgreSQL ON CONFLICT)。

        分块提交:PostgreSQL 单语句参数上限 32767,每行 11 字段,
        故每块最多 32767/11 ≈ 2978 行。取 500 行/块(5500 参数)留足余量。

        2026-07-27(W1-3):
        - ON CONFLICT 增加 WHERE 条件,仅当新数据 updated_at 更新才覆盖,
          避免缓冲重试的 stale 快照覆盖新鲜数据;
        - 失败时整批推入 Redis 重试缓冲(不丢失),返回 False。
        """
        if not batch:
            return True
        chunk_size = 500
        total_persisted = 0
        try:
            async with AsyncSessionLocal() as session:
                for i in range(0, len(batch), chunk_size):
                    chunk = batch[i : i + chunk_size]
                    stmt = pg_insert(TickerSnapshot).values(chunk)
                    stmt = stmt.on_conflict_do_update(
                        constraint="uq_ticker_exch_sym",
                        set_={
                            "last_price": stmt.excluded.last_price,
                            "bid": stmt.excluded.bid,
                            "ask": stmt.excluded.ask,
                            "high_24h": stmt.excluded.high_24h,
                            "low_24h": stmt.excluded.low_24h,
                            "change_pct_24h": stmt.excluded.change_pct_24h,
                            "volume_24h": stmt.excluded.volume_24h,
                            "quote_volume_24h": stmt.excluded.quote_volume_24h,
                            "updated_at": stmt.excluded.updated_at,
                        },
                        # stale 守卫:缓冲重试的旧快照不覆盖已更新的行
                        where=(stmt.excluded.updated_at > TickerSnapshot.updated_at),
                    )
                    await session.execute(stmt)
                    total_persisted += len(chunk)
                await session.commit()
            logger.debug("[all-tickers] 持久化 %d 条(分 %d 块)",
                         total_persisted, (len(batch) + chunk_size - 1) // chunk_size)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[all-tickers] 持久化 %d 条失败,转 Redis 重试缓冲: %s",
                len(batch), exc,
            )
            await self._buffer_batch(batch, chunk_size, str(exc)[:300])
            return False

    # ---------------- 持久化重试缓冲(W1-3) ----------------

    async def _buffer_batch(self, batch: list[dict], chunk_size: int, error: str) -> None:
        """将失败批次分块序列化推入 Redis 缓冲(容量上限,溢出旧块入死信)。"""
        try:
            from common.redis_client import get_redis

            redis = get_redis()
            for i in range(0, len(batch), chunk_size):
                chunk = batch[i : i + chunk_size]
                # datetime → isoformat 以便 JSON 序列化
                rows = [
                    {**row, "updated_at": row["updated_at"].isoformat()}
                    for row in chunk
                ]
                entry = json.dumps({
                    "rows": rows,
                    "attempts": 0,
                    "error": error,
                })
                # 容量上限保护:溢出时丢弃最旧块(rpop)并记 error(数据陈旧,丢弃可接受)
                current_len = await redis.llen(_PERSIST_BUFFER_KEY)
                if current_len >= _PERSIST_BUFFER_MAX_ENTRIES:
                    dropped = await redis.rpop(_PERSIST_BUFFER_KEY)
                    logger.error(
                        "[all-tickers] 持久化缓冲溢出(%d 块),丢弃最旧块(%d 字节): %s",
                        _PERSIST_BUFFER_MAX_ENTRIES,
                        len(dropped) if dropped else 0,
                        error,
                    )
                await redis.lpush(_PERSIST_BUFFER_KEY, entry)
            logger.info(
                "[all-tickers] %d 行已入持久化缓冲(分 %d 块)",
                len(batch), (len(batch) + chunk_size - 1) // chunk_size,
            )
        except Exception as exc:  # noqa: BLE001 - 缓冲失败仅告警,不阻断采集循环
            logger.error("[all-tickers] 持久化缓冲写入失败: %s", exc)

    async def _flush_persist_buffer(self) -> None:
        """每轮采集后冲刷缓冲:取出重试,成功移除/失败放回(attempts+1,超限入死信)。"""
        try:
            from common.redis_client import get_redis

            redis = get_redis()
            for _ in range(_PERSIST_FLUSH_PER_CYCLE):
                raw = await redis.rpop(_PERSIST_BUFFER_KEY)
                if raw is None:
                    return  # 缓冲空,结束
                try:
                    entry = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    logger.error("[all-tickers] 缓冲块反序列化失败,入死信")
                    await redis.lpush(_PERSIST_BUFFER_DEAD_KEY, raw)
                    continue
                # 还原 datetime
                rows = [
                    {**row, "updated_at": datetime.fromisoformat(row["updated_at"])}
                    for row in entry["rows"]
                ]
                attempts = int(entry.get("attempts", 0)) + 1
                # 直接 upsert(不走 _persist_batch,避免失败再次入缓冲造成递归)
                ok = await self._persist_rows_direct(rows)
                if ok:
                    logger.info("[all-tickers] 缓冲块重试成功(%d 行)", len(rows))
                    continue
                if attempts < _PERSIST_BUFFER_MAX_ATTEMPTS:
                    entry["attempts"] = attempts
                    await redis.lpush(_PERSIST_BUFFER_KEY, json.dumps(entry))
                else:
                    entry["attempts"] = attempts
                    entry["dead_at"] = datetime.now(timezone.utc).isoformat()
                    await redis.lpush(_PERSIST_BUFFER_DEAD_KEY, json.dumps(entry))
                    logger.error(
                        "[all-tickers] 缓冲块终败入死信(%d 行,已重试 %d 次)",
                        len(rows), attempts,
                    )
                # DB 大概率仍不可用,本轮不再继续冲刷
                return
        except Exception as exc:  # noqa: BLE001 - 冲刷异常不影响主采集流程
            logger.warning("[all-tickers] 冲刷持久化缓冲异常: %s", exc)

    async def _persist_rows_direct(self, rows: list[dict]) -> bool:
        """直接 upsert 单块行(缓冲重试用,失败不再入缓冲)。"""
        if not rows:
            return True
        try:
            async with AsyncSessionLocal() as session:
                stmt = pg_insert(TickerSnapshot).values(rows)
                stmt = stmt.on_conflict_do_update(
                    constraint="uq_ticker_exch_sym",
                    set_={
                        "last_price": stmt.excluded.last_price,
                        "bid": stmt.excluded.bid,
                        "ask": stmt.excluded.ask,
                        "high_24h": stmt.excluded.high_24h,
                        "low_24h": stmt.excluded.low_24h,
                        "change_pct_24h": stmt.excluded.change_pct_24h,
                        "volume_24h": stmt.excluded.volume_24h,
                        "quote_volume_24h": stmt.excluded.quote_volume_24h,
                        "updated_at": stmt.excluded.updated_at,
                    },
                    where=(stmt.excluded.updated_at > TickerSnapshot.updated_at),
                )
                await session.execute(stmt)
                await session.commit()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug("[all-tickers] 缓冲块 upsert 失败(%d 行): %s", len(rows), exc)
            return False


__all__ = ["AllTickersPoller"]
