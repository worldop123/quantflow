"""LLM 调用 Prometheus 监控指标。

定义四个核心指标(Counter / Histogram),并提供 ``ModelMetrics`` 单例与
``get_metrics_snapshot`` 快照接口(供 API / 前端查询)。

指标清单:
- ``llm_calls_total``:调用次数(标签 model / task_type / status=success|fail|ratelimited);
- ``llm_tokens_total``:token 用量(标签 model / type=prompt|completion);
- ``llm_latency_ms``:调用延迟直方图(标签 model);
- ``llm_ratelimit_total``:触发限流次数(标签 model)。

指标实例在模块级创建一次(prometheus_client 要求同名指标不可重复注册)。
``ModelMetrics`` 仅是对指标 ``inc/observe`` 的薄封装,单例模式。
"""

from __future__ import annotations

from typing import Any

from prometheus_client import REGISTRY, Counter, Histogram

# LLM 调用总次数(标签:模型 / 任务类型 / 状态)
llm_calls_total = Counter(
    "llm_calls_total",
    "LLM 调用总次数",
    ["model", "task_type", "status"],
)
# LLM token 用量(标签:模型 / 类型 prompt|completion)
llm_tokens_total = Counter(
    "llm_tokens_total",
    "LLM token 用量",
    ["model", "type"],
)
# LLM 调用延迟(毫秒,直方图)
llm_latency_ms = Histogram(
    "llm_latency_ms",
    "LLM 调用延迟(毫秒)",
    ["model"],
)
# LLM 触发限流次数
llm_ratelimit_total = Counter(
    "llm_ratelimit_total",
    "LLM 触发限流次数",
    ["model"],
)


class ModelMetrics:
    """指标记录单例。

    prometheus_client 的 Counter / Histogram 自身线程/协程安全,
    ``inc`` / ``observe`` 可直接在协程中调用,无需额外加锁。
    """

    _instance: "ModelMetrics | None" = None

    def __new__(cls) -> "ModelMetrics":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def update(
        self,
        *,
        model: str,
        task_type: str,
        status: str,  # success | fail | ratelimited
        usage: dict[str, int] | None = None,
        latency_ms: int = 0,
    ) -> None:
        """记录一次 LLM 调用结果。

        Args:
            model: 实际使用的模型名(回显值)。
            task_type: 任务类型字符串(TaskType.value)。
            status: 调用状态(success / fail / ratelimited)。
            usage: token 用量(含 prompt_tokens / completion_tokens)。
            latency_ms: 调用耗时(毫秒)。
        """
        if not model:
            model = "unknown"
        llm_calls_total.labels(model=model, task_type=task_type, status=status).inc()
        if usage:
            llm_tokens_total.labels(model=model, type="prompt").inc(
                int(usage.get("prompt_tokens", 0))
            )
            llm_tokens_total.labels(model=model, type="completion").inc(
                int(usage.get("completion_tokens", 0))
            )
        if latency_ms > 0:
            llm_latency_ms.labels(model=model).observe(float(latency_ms))
        if status == "ratelimited":
            llm_ratelimit_total.labels(model=model).inc()


def get_metrics_snapshot() -> dict[str, Any]:
    """返回指标快照(扁平字典,供 API / 前端用)。

    遍历 prometheus 默认注册表,将每个样本按 ``name{labels}`` 键聚合。
    直方图会产生 ``_bucket`` / ``_sum`` / ``_count`` 多个样本,一并返回。
    """
    snapshot: dict[str, Any] = {}
    for metric in REGISTRY.collect():
        for sample in metric.samples:
            labels = sample.labels or {}
            if labels:
                label_str = ",".join(f'{k}="{v}"' for k, v in labels.items())
                key = f"{sample.name}{{{label_str}}}"
            else:
                key = sample.name
            snapshot[key] = sample.value
    return snapshot


__all__ = [
    "llm_calls_total",
    "llm_tokens_total",
    "llm_latency_ms",
    "llm_ratelimit_total",
    "ModelMetrics",
    "get_metrics_snapshot",
]
