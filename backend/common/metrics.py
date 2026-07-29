"""业务 Prometheus 监控指标(补充 LLM 之外的业务 / 交易 / 风控 / HTTP 指标)。

已有指标(不在本模块重复定义):
- ``ai/agents/metrics.py``:llm_calls_total / llm_tokens_total / llm_latency_ms /
  llm_ratelimit_total(LLM 调用);
- ``market_data/health.py``:market_data_last_update_timestamp /
  market_data_reconnect_total / market_data_stale_total /
  market_data_latency_seconds(行情新鲜度,标签 exchange+symbol)。

本模块补充的指标(供 Grafana 看板与 Prometheus 告警消费):
- ``orders_total``(Counter):订单数,标签 tenant_id / exchange / side / status;
- ``positions_open``(Gauge):开仓持仓数,标签 tenant_id / exchange;
- ``pnl_total``(Gauge):累计盈亏(USD),标签 tenant_id;
- ``circuit_breaker_state``(Gauge):熔断状态(0=closed, 0.5=half_open, 1=open),
  标签 tenant_id;
- ``ghost_positions_detected``(Counter):幽灵持仓检测次数;
- ``market_data_latency_ms``(Histogram):行情延迟(毫秒),标签 exchange;
- ``tenant_drawdown_pct``(Gauge):租户回撤百分比,标签 tenant_id;
- ``http_requests_total``(Counter):HTTP 请求总数,标签 method / path / status;
- ``http_request_duration_seconds``(Histogram):HTTP 请求延迟(秒),
  标签 method / path。

指标实例在模块级创建一次。为兼容测试 / 热重载场景下同进程多次导入,
使用 ``_get_or_create_*`` 工具:已注册则复用默认注册表中的同名指标,避免
``ValueError: Duplicated timeseries``。

所有 ``record_*`` / ``set_*`` 均为薄封装,prometheus_client 自身线程 / 协程安全,
可在协程中直接调用。
"""

from __future__ import annotations

import time
from typing import Any

from prometheus_client import REGISTRY, Counter, Gauge, Histogram

# 熔断状态 -> 数值映射(0 closed / 0.5 half_open / 1 open)
_CB_STATE_VALUE: dict[str, float] = {
    "closed": 0.0,
    "half_open": 0.5,
    "open": 1.0,
}


# ---------------- 指标注册(幂等,兼容重复导入)----------------


def _get_or_create_counter(name: str, doc: str, labels: list[str]) -> Counter:
    """获取或创建 Counter,已注册时复用默认注册表中的同名指标。"""
    collector = REGISTRY._names_to_collectors.get(name)  # type: ignore[attr-defined]
    if isinstance(collector, Counter):
        return collector
    return Counter(name, doc, labels)


def _get_or_create_gauge(name: str, doc: str, labels: list[str]) -> Gauge:
    """获取或创建 Gauge,已注册时复用。"""
    collector = REGISTRY._names_to_collectors.get(name)  # type: ignore[attr-defined]
    if isinstance(collector, Gauge):
        return collector
    return Gauge(name, doc, labels)


def _get_or_create_histogram(name: str, doc: str, labels: list[str]) -> Histogram:
    """获取或创建 Histogram,已注册时复用。"""
    collector = REGISTRY._names_to_collectors.get(name)  # type: ignore[attr-defined]
    if isinstance(collector, Histogram):
        return collector
    return Histogram(name, doc, labels)


# 订单总数(标签:租户 / 交易所 / 方向 buy|sell|close / 状态)
orders_total = _get_or_create_counter(
    "orders_total",
    "订单总数",
    ["tenant_id", "exchange", "side", "status"],
)
# 开仓持仓数(标签:租户 / 交易所)
positions_open = _get_or_create_gauge(
    "positions_open",
    "开仓持仓数",
    ["tenant_id", "exchange"],
)
# 累计盈亏(USD,标签:租户)
pnl_total = _get_or_create_gauge(
    "pnl_total",
    "累计盈亏(USD)",
    ["tenant_id"],
)
# 熔断状态(0=closed 0.5=half_open 1=open,标签:租户)
circuit_breaker_state = _get_or_create_gauge(
    "circuit_breaker_state",
    "熔断状态(0=closed 0.5=half_open 1=open)",
    ["tenant_id"],
)
# 幽灵持仓检测次数
ghost_positions_detected = _get_or_create_counter(
    "ghost_positions_detected",
    "幽灵持仓检测次数",
    [],
)
# P0-C2:持仓保护挂单失败次数(标签:租户/交易所/币种/兜底结果)
# fallback="local"=本地监控兜底成功 / "none"=裸仓告警
# 告警规则:rate(position_protection_failed_total{fallback="none"}[5m]) > 0
position_protection_failed_total = _get_or_create_counter(
    "position_protection_failed_total",
    "持仓保护(止盈止损)挂单失败次数",
    ["tenant_id", "exchange", "symbol", "fallback"],
)
# 行情延迟(毫秒,标签:交易所)
market_data_latency_ms = _get_or_create_histogram(
    "market_data_latency_ms",
    "行情延迟(毫秒)",
    ["exchange"],
)
# 租户回撤百分比(标签:租户)
tenant_drawdown_pct = _get_or_create_gauge(
    "tenant_drawdown_pct",
    "租户回撤百分比",
    ["tenant_id"],
)
# HTTP 请求总数(标签:方法 / 路径 / 状态码)
http_requests_total = _get_or_create_counter(
    "http_requests_total",
    "HTTP 请求总数",
    ["method", "path", "status"],
)
# HTTP 请求延迟(秒,标签:方法 / 路径)
http_request_duration_seconds = _get_or_create_histogram(
    "http_request_duration_seconds",
    "HTTP 请求延迟(秒)",
    ["method", "path"],
)


# ---------------- 业务指标记录接口 ----------------


def record_order(
    *, tenant_id: str, exchange: str, side: str, status: str, count: int = 1
) -> None:
    """记录一笔订单结果(下单 / 成交 / 失败均调用,status 取交易所返回状态)。"""
    orders_total.labels(
        tenant_id=tenant_id or "",
        exchange=exchange or "",
        side=side or "",
        status=status or "",
    ).inc(count)


def set_positions_open(*, tenant_id: str, exchange: str, count: float) -> None:
    """设置某租户在某交易所的开仓持仓数(Gauge 绝对值)。"""
    positions_open.labels(
        tenant_id=tenant_id or "", exchange=exchange or ""
    ).set(count)


def set_pnl_total(*, tenant_id: str, pnl_usd: float) -> None:
    """设置某租户的累计盈亏(USD,Gauge 绝对值)。"""
    pnl_total.labels(tenant_id=tenant_id or "").set(pnl_usd)


def set_circuit_breaker_state(*, tenant_id: str, state: str) -> None:
    """设置租户熔断状态(state 取 CircuitBreakerState.value:closed/half_open/open)。"""
    value = _CB_STATE_VALUE.get(state, 0.0)
    circuit_breaker_state.labels(tenant_id=tenant_id or "").set(value)


def record_ghost_positions_detected(count: int = 1) -> None:
    """记录一次幽灵持仓检测(count 为本次发现的差异条数)。"""
    ghost_positions_detected.inc(count)


def observe_market_latency_ms(*, exchange: str, latency_ms: float) -> None:
    """观察一次行情延迟(毫秒)。"""
    if latency_ms < 0:
        return
    market_data_latency_ms.labels(exchange=exchange or "").observe(float(latency_ms))


def set_tenant_drawdown_pct(*, tenant_id: str, drawdown_pct: float) -> None:
    """设置租户当前回撤百分比(>=0)。"""
    if drawdown_pct < 0:
        drawdown_pct = 0.0
    tenant_drawdown_pct.labels(tenant_id=tenant_id or "").set(float(drawdown_pct))


# ---------------- HTTP 指标中间件 ----------------


class MetricsMiddleware:
    """Starlette 中间件:记录 HTTP 请求总数与延迟。

    path 使用匹配到的路由模板(如 ``/api/v1/traders/{id}``)以避免高基数;
    未匹配到路由时回退到原始路径。延迟含中间件链路耗时。

    用法::
        app.add_middleware(MetricsMiddleware)
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        # 仅记录 HTTP 请求(lifespan / websocket 不计)
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "")
        # 路由模板在 ASGI 路由匹配后写入 scope["route"];此处先记录原始 path,
        # 请求结束后再读取 route.path(若可用)。
        raw_path = scope.get("path", "")
        status_code = {"value": 0}

        async def _send(message: Any) -> None:
            if message["type"] == "http.response.start":
                status_code["value"] = message.get("status", 0)
            await send(message)

        start = time.perf_counter()
        try:
            await self.app(scope, receive, _send)
        finally:
            duration = time.perf_counter() - start
            # 优先用路由模板降低基数;无模板时回退原始 path
            route = scope.get("route")
            path = getattr(route, "path", None) or raw_path
            http_requests_total.labels(
                method=method, path=path, status=str(status_code["value"])
            ).inc()
            http_request_duration_seconds.labels(method=method, path=path).observe(
                duration
            )


__all__ = [
    "orders_total",
    "positions_open",
    "pnl_total",
    "circuit_breaker_state",
    "ghost_positions_detected",
    "position_protection_failed_total",
    "market_data_latency_ms",
    "tenant_drawdown_pct",
    "http_requests_total",
    "http_request_duration_seconds",
    "record_order",
    "set_positions_open",
    "set_pnl_total",
    "set_circuit_breaker_state",
    "record_ghost_positions_detected",
    "observe_market_latency_ms",
    "set_tenant_drawdown_pct",
    "MetricsMiddleware",
]
