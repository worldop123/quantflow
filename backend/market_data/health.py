"""行情质量监控:新鲜度检测、stale 告警、Prometheus 指标、REST 兜底切换。

职责:
- 监控每个 exchange+symbol 的行情新鲜度(最后更新时间)。
- 超过阈值(默认 10s 无更新)标记 stale,触发告警日志与 stale 回调(用于切换 REST 兜底)。
- 通过 subscriber 上报的 record_reconnect 记录重连次数(WebSocket 断连检测)。
- 暴露 Prometheus 指标:最近更新时间戳、重连次数、stale 次数、行情延迟分布。

绝不伪造行情:仅监控真实数据到达情况,超阈值标记 stale 并告警,不生成任何合成数据。
prometheus_client 未安装时降级为空实现,不影响主流程。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

from common.config import settings
from common.metrics import observe_market_latency_ms

logger = logging.getLogger(__name__)

try:
    from prometheus_client import Counter, Gauge, Histogram

    _PROM_AVAILABLE = True
except ImportError:  # prometheus_client 未安装时降级为空实现
    _PROM_AVAILABLE = False


if _PROM_AVAILABLE:
    _LAST_UPDATE: Gauge | None = Gauge(
        "market_data_last_update_timestamp",
        "最近一次行情更新时间(unix 秒)",
        ["exchange", "symbol"],
    )
    _RECONNECT_TOTAL: Counter | None = Counter(
        "market_data_reconnect_total",
        "行情连接重连次数",
        ["exchange"],
    )
    _STALE_TOTAL: Counter | None = Counter(
        "market_data_stale_total",
        "行情 stale 标记次数",
        ["exchange", "symbol"],
    )
    _LATENCY: Histogram | None = Histogram(
        "market_data_latency_seconds",
        "行情延迟(秒)",
        ["exchange", "symbol"],
    )
else:
    _LAST_UPDATE = None
    _RECONNECT_TOTAL = None
    _STALE_TOTAL = None
    _LATENCY = None


# stale 回调签名:(exchange, symbol) -> 同步或异步
StaleCallback = Callable[[str, str], Awaitable[None] | None]


class MarketDataHealthMonitor:
    """行情健康监控器:周期性检查每个 exchange+symbol 的新鲜度。

    Args:
        stale_threshold_sec: 行情新鲜度阈值(秒),超过则标记 stale;默认取配置。
        check_interval_sec: 监控循环检查间隔(秒)。
    """

    def __init__(
        self,
        stale_threshold_sec: float | None = None,
        check_interval_sec: float = 5.0,
    ) -> None:
        self._stale_threshold = stale_threshold_sec or settings.market_data_stale_threshold_sec
        self._check_interval = check_interval_sec
        # (exchange, symbol) -> 最后更新 unix 秒(wall clock,供 Prometheus / REST 查询展示)
        self._last_update: dict[tuple[str, str], float] = {}
        # (exchange, symbol) -> 最后更新 monotonic 秒(单调时钟,供 stale gap 计算)
        # 2026-07-26 CLEAN-11:此前仅用 time.time(),NTP 回拨时 gap=now-last 变负,
        # gap > threshold 永不成立 → stale 检测静默失效,可能用过期行情做交易决策。
        # monotonic clock 单调递增,不受 NTP / 系统时钟调整影响,gap 计算正确。
        self._last_update_monotonic: dict[tuple[str, str], float] = {}
        # exchange -> 重连次数
        self._reconnect_counts: dict[str, int] = {}
        # 已标记 stale 的键,避免重复告警;收到新数据后清除
        self._stale_marked: set[tuple[str, str]] = set()
        # stale 回调(用于触发 REST 兜底)
        self._stale_callbacks: list[StaleCallback] = []
        self._task: asyncio.Task[None] | None = None
        self._running = False

    # ---------------- 生命周期 ----------------

    def start(self) -> None:
        """启动后台监控循环。"""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run(), name="md-health")

    async def stop(self) -> None:
        """停止监控循环。"""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    # ---------------- 上报接口(供 subscriber / bus 调用) ----------------

    def record_update(
        self,
        exchange: str,
        symbol: str,
        latency_sec: float | None = None,
    ) -> None:
        """记录一次真实行情到达(数据驱动心跳)。"""
        now = time.time()
        now_mono = time.monotonic()
        key = (exchange, symbol)
        self._last_update[key] = now
        self._last_update_monotonic[key] = now_mono
        self._stale_marked.discard(key)  # 恢复健康
        if _PROM_AVAILABLE and _LAST_UPDATE is not None:
            _LAST_UPDATE.labels(exchange=exchange, symbol=symbol).set(now)
        if _PROM_AVAILABLE and _LATENCY is not None and latency_sec is not None:
            _LATENCY.labels(exchange=exchange, symbol=symbol).observe(latency_sec)
        # 同步记录毫秒级延迟(按交易所维度,供风控看板 p99 与告警)
        if latency_sec is not None:
            observe_market_latency_ms(
                exchange=exchange, latency_ms=latency_sec * 1000.0
            )

    def record_reconnect(self, exchange: str) -> None:
        """记录一次 WebSocket 重连(由 subscriber 在重连时调用)。"""
        self._reconnect_counts[exchange] = self._reconnect_counts.get(exchange, 0) + 1
        if _PROM_AVAILABLE and _RECONNECT_TOTAL is not None:
            _RECONNECT_TOTAL.labels(exchange=exchange).inc()
        logger.warning(
            "[health] 交易所 %s 触发重连(累计 %d 次)",
            exchange,
            self._reconnect_counts[exchange],
        )

    def on_stale(self, callback: StaleCallback) -> None:
        """注册 stale 回调:某 exchange+symbol 持续 stale 时触发(用于切换 REST 兜底)。"""
        self._stale_callbacks.append(callback)

    def is_stale(self, exchange: str, symbol: str) -> bool:
        """查询某 exchange+symbol 是否处于 stale 状态。"""
        return (exchange, symbol) in self._stale_marked

    def last_update(self, exchange: str, symbol: str) -> float | None:
        """查询某 exchange+symbol 的最后更新时间(unix 秒),无记录返回 None。"""
        return self._last_update.get((exchange, symbol))

    # ---------------- 监控循环 ----------------

    async def _run(self) -> None:
        while self._running:
            try:
                await self._check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("[health] 监控循环异常: %s", exc)
            await asyncio.sleep(self._check_interval)

    async def _check(self) -> None:
        """遍历所有已记录的 exchange+symbol,检测新鲜度。"""
        # 2026-07-26 CLEAN-11:用 monotonic clock 计算 gap,不受 NTP / 系统时钟回拨影响。
        # wall clock (time.time()) 仅用于 Prometheus 指标展示,不参与 stale 判定。
        now_mono = time.monotonic()
        for key, last_mono in list(self._last_update_monotonic.items()):
            gap = now_mono - last_mono
            if gap > self._stale_threshold and key not in self._stale_marked:
                exchange, symbol = key
                self._stale_marked.add(key)
                if _PROM_AVAILABLE and _STALE_TOTAL is not None:
                    _STALE_TOTAL.labels(exchange=exchange, symbol=symbol).inc()
                logger.error(
                    "[health] 行情 stale:%s %s 已 %.1fs 无更新(阈值 %.1fs),标记过期",
                    exchange,
                    symbol,
                    gap,
                    self._stale_threshold,
                )
                # 触发 stale 回调(REST 兜底切换等)
                for cb in list(self._stale_callbacks):
                    try:
                        result = cb(exchange, symbol)
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[health] stale 回调异常: %s", exc)
