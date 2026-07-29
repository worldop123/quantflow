"""端到端延迟追踪中间件(LatencyMonitor 单例 + Prometheus 指标)。

目标:覆盖全链路「行情接收 → 数据清洗 → 指标计算 → AI 决策 → 风控审批 → 下单」,
为每一段(stage)记录耗时并暴露 ``trading_latency_seconds`` Histogram,供 Grafana
看板与超阈值告警消费。

提供三种接入方式(按需选用,均零侵入失败安全):
- 上下文管理器: ``async with monitor.track("ai"):``
- 异步装饰器:   ``@latency_tracked("risk")``
- 手动记录:     ``monitor.observe("order_place", 0.12)``

设计要点:
- 单例 + 幂等指标注册(复用 ``_get_or_create_histogram`` 模式,兼容热重载 / 重复导入);
- 超阈值(默认 200ms)记录告警日志并递增 ``trading_latency_over_threshold_total``
  Counter,便于告警规则(如 rate > 0)消费;
- 保留最近 N 条样本的环形缓冲(供 /metrics 之外的快速诊断接口读取);
- 全部记录失败安全(Prometheus 异常 / 缓冲异常不阻断主链路)。
"""

from __future__ import annotations

import functools
import logging
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import Any, Callable, Coroutine, Deque

from prometheus_client import REGISTRY, Counter, Histogram

logger = logging.getLogger(__name__)

# 端到端延迟告警阈值(秒);超过即记日志并递增 over_threshold 计数。
# 配置目标 < 200ms,此处取 0.2 作为告警线。
LATENCY_THRESHOLD_SEC: float = 0.2

# 各 stage 环形缓冲保留的最近样本数(供诊断接口读取,非 Prometheus 路径)
_RECENT_SAMPLE_LIMIT: int = 256

# 标准 stage 名(非强制约束,仅文档化;调用方可传入自定义 stage)
STAGE_MARKET_RECEIVE = "market_receive"
STAGE_CLEANING = "cleaning"
STAGE_INDICATOR = "indicator"
STAGE_AI = "ai"
STAGE_RISK = "risk"
STAGE_ORDER_PLACE = "order_place"
STAGE_END_TO_END = "end_to_end"

# Histogram bucket(秒):覆盖 5ms ~ 2s,聚焦 200ms 内的细分度
_LATENCY_BUCKETS = (
    0.005, 0.010, 0.025, 0.050, 0.075, 0.100, 0.150, 0.200,
    0.300, 0.500, 0.750, 1.000, 1.500, 2.000, 5.000,
)


# ---------------- 指标注册(幂等)----------------


def _get_or_create_histogram(name: str, doc: str, labels: list[str], buckets: tuple[float, ...]) -> Histogram:
    """获取或创建 Histogram,已注册时复用默认注册表中的同名指标(兼容热重载)。"""
    collector = REGISTRY._names_to_collectors.get(name)  # type: ignore[attr-defined]
    if isinstance(collector, Histogram):
        return collector
    return Histogram(name, doc, labels, buckets=buckets)


def _get_or_create_counter(name: str, doc: str, labels: list[str]) -> Counter:
    """获取或创建 Counter,已注册时复用。"""
    collector = REGISTRY._names_to_collectors.get(name)  # type: ignore[attr-defined]
    if isinstance(collector, Counter):
        return collector
    return Counter(name, doc, labels)


# 交易全链路延迟(秒),按 stage 分维度
trading_latency_seconds = _get_or_create_histogram(
    "trading_latency_seconds",
    "交易全链路各环节延迟(秒)",
    ["stage"],
    buckets=_LATENCY_BUCKETS,
)

# 延迟超阈值(告警线)次数,标签 stage
trading_latency_over_threshold_total = _get_or_create_counter(
    "trading_latency_over_threshold_total",
    "交易链路延迟超阈值次数(stage 维度)",
    ["stage"],
)


# ---------------- 监控单例 ----------------


class LatencyMonitor:
    """端到端延迟监控单例。

    全系统共享一个实例(``get_monitor`` 返回单例),提供:
    - ``track(stage)``: 异步上下文管理器,自动计时并记录;
    - ``observe(stage, seconds)``: 手动记录一次耗时;
    - ``recent_samples(stage)``: 返回最近 N 条样本(诊断用)。

    所有方法均失败安全:指标记录 / 缓冲异常不影响调用方主链路。
    """

    _instance: LatencyMonitor | None = None

    def __init__(self, threshold_sec: float = LATENCY_THRESHOLD_SEC) -> None:
        self._threshold = float(threshold_sec)
        # stage -> 环形缓冲(最近 N 条延迟秒数);异步读写无需加锁,
        # 单事件循环内无真并发,deque 自身线程安全且 append/popleft 为原子操作。
        self._samples: dict[str, Deque[float]] = {}

    @classmethod
    def get_instance(cls) -> LatencyMonitor:
        """返回(惰性创建)全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例(主要用于测试)。"""
        cls._instance = None

    # ---- 记录接口 ----

    def observe(self, stage: str, seconds: float) -> None:
        """记录一次耗时到 Prometheus + 环形缓冲。

        ``seconds`` 为负或 NaN 时跳过(容错)。超阈值时记录告警计数与日志。
        """
        if not stage:
            return
        try:
            if seconds < 0 or seconds != seconds:  # NaN 检测
                return
            trading_latency_seconds.labels(stage=stage).observe(float(seconds))
            # 环形缓冲(惰性创建,避免无端 stage 堆积)
            buf = self._samples.get(stage)
            if buf is None:
                buf = deque(maxlen=_RECENT_SAMPLE_LIMIT)
                self._samples[stage] = buf
            buf.append(float(seconds))
            if seconds > self._threshold:
                trading_latency_over_threshold_total.labels(stage=stage).inc()
                logger.warning(
                    "[latency] stage=%s 耗时 %.1fms 超阈值 %.0fms",
                    stage, seconds * 1000.0, self._threshold * 1000.0,
                )
        except Exception:  # noqa: BLE001 - 监控异常绝不阻断主链路
            logger.debug("[latency] 记录延迟异常 stage=%s", stage, exc_info=True)

    @asynccontextmanager
    async def track(self, stage: str) -> Any:
        """异步上下文管理器:自动计时并在退出时记录。

        用法::

            async with monitor.track("ai"):
                resp = await llm.chat(...)
        """
        start = time.perf_counter()
        try:
            yield
        finally:
            self.observe(stage, time.perf_counter() - start)

    def recent_samples(self, stage: str) -> list[float]:
        """返回某 stage 最近 N 条延迟样本(秒);无记录返回空列表。"""
        buf = self._samples.get(stage)
        if not buf:
            return []
        return list(buf)


# ---------------- 模块级便捷对象 / 装饰器 ----------------

# 模块级单例,供直接 ``from common.latency import monitor`` 使用
monitor = LatencyMonitor.get_instance()


def latency_tracked(stage: str) -> Callable[[Callable[..., Coroutine[Any, Any, Any]]], Callable[..., Coroutine[Any, Any, Any]]]:
    """异步函数装饰器:自动包裹 ``track(stage)`` 计时。

    仅对 ``async def`` 函数生效;同步函数请用 ``track`` 上下文管理器或手动 ``observe``。
    """

    def decorator(
        func: Callable[..., Coroutine[Any, Any, Any]],
    ) -> Callable[..., Coroutine[Any, Any, Any]]:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            start = time.perf_counter()
            try:
                return await func(*args, **kwargs)
            finally:
                monitor.observe(stage, time.perf_counter() - start)

        return wrapper

    return decorator


def get_monitor() -> LatencyMonitor:
    """返回全局 LatencyMonitor 单例。"""
    return LatencyMonitor.get_instance()


__all__ = [
    "LatencyMonitor",
    "monitor",
    "get_monitor",
    "latency_tracked",
    "trading_latency_seconds",
    "trading_latency_over_threshold_total",
    "LATENCY_THRESHOLD_SEC",
    "STAGE_MARKET_RECEIVE",
    "STAGE_CLEANING",
    "STAGE_INDICATOR",
    "STAGE_AI",
    "STAGE_RISK",
    "STAGE_ORDER_PLACE",
    "STAGE_END_TO_END",
]
