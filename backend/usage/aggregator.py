"""LLM 用量聚合器:解析 prometheus 快照 + 查询 DB 历史日志,组装前端响应。

数据源:
- 实时累计:``ai.agents.metrics.get_metrics_snapshot()``(prometheus Counter,累计不重置);
- 历史趋势:``common.models.LLMCallLog``(recorder 后台任务持久化的增量日志)。

响应结构对齐前端 ``TokenUsageResponse`` / ``TokenTrendResponse`` / ``ModelUsageItem``。
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

from ai.agents.metrics import get_metrics_snapshot
from common.config import settings
from common.db import AsyncSessionLocal
from common.models import LLMCallLog

logger = logging.getLogger(__name__)

# prometheus 快照键中标签解析正则:llm_calls_total{model="x",task_type="y",status="z"}
_LABEL_RE = re.compile(r"^([a-zA-Z_:]+)\{(.*)\}$")


def _parse_labels(label_str: str) -> dict[str, str]:
    """解析 ``k="v",k2="v2"`` 形式标签字符串为字典。"""
    labels: dict[str, str] = {}
    for part in label_str.split(","):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            labels[k.strip()] = v.strip().strip('"')
    return labels


def _snapshot_to_model_aggregates() -> dict[str, dict[str, Any]]:
    """解析 prometheus 快照,按 model 聚合调用数 / token / 延迟 / 限流。

    返回 ``{model: {calls, success, fail, ratelimited, prompt_tokens,
    completion_tokens, latency_sum, latency_count}}``。
    """
    try:
        snapshot = get_metrics_snapshot()
    except Exception as exc:  # noqa: BLE001 - 指标读取失败降级返回空
        logger.warning("读取 prometheus 指标快照失败: %s", exc)
        return {}

    agg: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "calls": 0,
            "success": 0,
            "fail": 0,
            "ratelimited_status": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "latency_sum": 0.0,
            "latency_count": 0,
            "ratelimited_total": 0,
        }
    )

    for key, value in snapshot.items():
        match = _LABEL_RE.match(key)
        if not match:
            continue
        metric_name, label_str = match.group(1), match.group(2)
        labels = _parse_labels(label_str)
        model = labels.get("model", "unknown")
        entry = agg[model]
        val = float(value)

        if metric_name == "llm_calls_total":
            entry["calls"] += val
            status = labels.get("status", "")
            if status == "success":
                entry["success"] += val
            elif status == "fail":
                entry["fail"] += val
            elif status == "ratelimited":
                entry["ratelimited_status"] += val
        elif metric_name == "llm_tokens_total":
            ttype = labels.get("type", "")
            if ttype == "prompt":
                entry["prompt_tokens"] += val
            elif ttype == "completion":
                entry["completion_tokens"] += val
        elif metric_name == "llm_latency_ms_sum":
            entry["latency_sum"] += val
        elif metric_name == "llm_latency_ms_count":
            entry["latency_count"] += val
        elif metric_name == "llm_ratelimit_total":
            entry["ratelimited_total"] += val

    return dict(agg)


def _provider_of(model: str) -> str:
    """根据模型名推断供应商类别(供前端分组展示)。"""
    name = (model or "").lower()
    if "deepseek" in name:
        return "deepseek"
    if "custom" in name:
        return "custom"
    if any(k in name for k in ("qwen", "glm", "zhipu", "kimi", "mimo", "siliconflow", "agnes")):
        return "free"
    return "other"


def _cost_for_tokens(total_tokens: int) -> Decimal:
    """按配置费率估算成本(USD)。费率=0 时不估算(返回 0)。"""
    if settings.llm_cost_per_1m_tokens <= 0:
        return Decimal("0")
    return (Decimal(total_tokens) * Decimal(str(settings.llm_cost_per_1m_tokens))) / Decimal("1000000")


async def get_usage_aggregate(start: datetime | None = None, end: datetime | None = None) -> dict[str, Any]:
    """组装 TokenUsageResponse:实时累计总量 + 各模型明细。

    Args:
        start/end: 时间范围(当前仅用于 DB 明细过滤;prometheus 累计指标为全量,
            不支持时间范围回溯,故总量取实时累计)。

    Returns:
        与前端 ``TokenUsageResponse`` 对齐的字典。
    """
    agg = _snapshot_to_model_aggregates()

    total_calls = 0
    total_success = 0
    total_prompt = 0
    total_completion = 0
    total_ratelimited = 0
    latency_sum = 0.0
    latency_count = 0
    by_model: list[dict[str, Any]] = []

    for model, e in agg.items():
        calls = int(e["calls"])
        prompt = int(e["prompt_tokens"])
        completion = int(e["completion_tokens"])
        total_tokens = prompt + completion
        success = int(e["success"])
        rate = int(e["ratelimited_total"])
        avg_lat = int(e["latency_sum"] / e["latency_count"]) if e["latency_count"] > 0 else 0

        # 过滤零活动模型(prometheus 标签预注册产生的空样本,避免看板出现 0 调用噪声行)
        if calls == 0 and total_tokens == 0 and rate == 0:
            continue

        total_calls += calls
        total_success += success
        total_prompt += prompt
        total_completion += completion
        total_ratelimited += rate
        latency_sum += e["latency_sum"]
        latency_count += e["latency_count"]

        by_model.append({
            "model": model,
            "provider": _provider_of(model),
            "calls": calls,
            "total_tokens": total_tokens,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "success_rate": round(success / calls, 4) if calls > 0 else 0.0,
            "rate_limited": rate,
            "avg_latency_ms": avg_lat,
            "cost_usd": float(_cost_for_tokens(total_tokens)),
        })

    # by_model 按调用量降序
    by_model.sort(key=lambda x: x["calls"], reverse=True)

    success_rate = round(total_success / total_calls, 4) if total_calls > 0 else 0.0
    avg_latency = int(latency_sum / latency_count) if latency_count > 0 else 0
    total_tokens = total_prompt + total_completion

    return {
        "total_tokens": total_tokens,
        "total_cost_usd": float(_cost_for_tokens(total_tokens)),
        "total_calls": total_calls,
        "success_rate": success_rate,
        "rate_limited": total_ratelimited,
        "avg_latency_ms": avg_latency,
        "by_model": by_model,
    }


async def get_models_breakdown(start: datetime | None = None, end: datetime | None = None) -> list[dict[str, Any]]:
    """组装 ModelUsageItem[]:各模型调用量明细(成功率/限流/延迟)。

    优先用 prometheus 实时累计;无指标时回退查 DB 日志聚合。
    """
    agg = _snapshot_to_model_aggregates()
    if agg:
        # 复用 get_usage_aggregate 的 by_model
        usage = await get_usage_aggregate(start, end)
        return usage["by_model"]

    # 无 prometheus 指标时回退查 DB(历史聚合)
    return await _models_from_db(start, end)


async def _models_from_db(start: datetime | None, end: datetime | None) -> list[dict[str, Any]]:
    """从 LLMCallLog 聚合各模型明细(prometheus 无指标时回退)。"""
    now = datetime.now(timezone.utc)
    if end is None:
        end = now
    if start is None:
        start = end - timedelta(days=30)

    try:
        async with AsyncSessionLocal() as session:
            stmt = (
                select(
                    LLMCallLog.model,
                    func.sum(LLMCallLog.calls).label("calls"),
                    func.sum(LLMCallLog.prompt_tokens).label("prompt_tokens"),
                    func.sum(LLMCallLog.completion_tokens).label("completion_tokens"),
                    func.sum(LLMCallLog.ratelimited).label("ratelimited"),
                    func.avg(LLMCallLog.avg_latency_ms).label("avg_latency_ms"),
                )
                .where(LLMCallLog.created_at >= start, LLMCallLog.created_at <= end)
                .group_by(LLMCallLog.model)
            )
            result = await session.execute(stmt)
            rows = result.all()
    except Exception as exc:  # noqa: BLE001
        logger.warning("查询 LLMCallLog 模型明细失败: %s", exc)
        return []

    items: list[dict[str, Any]] = []
    for row in rows:
        model = row.model
        calls = int(row.calls or 0)
        prompt = int(row.prompt_tokens or 0)
        completion = int(row.completion_tokens or 0)
        total_tokens = prompt + completion
        items.append({
            "model": model,
            "provider": _provider_of(model),
            "calls": calls,
            "total_tokens": total_tokens,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "success_rate": 0.0,  # DB 增量日志未拆 success/fail 状态行,暂不提供
            "rate_limited": int(row.ratelimited or 0),
            "avg_latency_ms": int(row.avg_latency_ms or 0),
            "cost_usd": float(_cost_for_tokens(total_tokens)),
        })
    items.sort(key=lambda x: x["calls"], reverse=True)
    return items


async def get_trend(
    granularity: str = "day",
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[str, Any]:
    """组装 TokenTrendResponse:按天/周/月聚合 LLMCallLog 历史趋势。

    Args:
        granularity: ``day`` / ``week`` / ``month``。
        start/end: 时间范围(默认最近 30 天)。
    """
    now = datetime.now(timezone.utc)
    if end is None:
        end = now
    if start is None:
        start = end - timedelta(days=30)

    # PostgreSQL date_trunc 按粒度聚合;粒度校验
    gran = granularity if granularity in ("day", "week", "month") else "day"
    try:
        async with AsyncSessionLocal() as session:
            stmt = (
                select(
                    func.date_trunc(gran, LLMCallLog.created_at).label("bucket"),
                    func.sum(LLMCallLog.prompt_tokens).label("prompt_tokens"),
                    func.sum(LLMCallLog.completion_tokens).label("completion_tokens"),
                    func.sum(LLMCallLog.calls).label("calls"),
                )
                .where(LLMCallLog.created_at >= start, LLMCallLog.created_at <= end)
                .group_by("bucket")
                .order_by("bucket")
            )
            result = await session.execute(stmt)
            rows = result.all()
    except Exception as exc:  # noqa: BLE001
        logger.warning("查询 LLMCallLog 趋势失败: %s", exc)
        rows = []

    points: list[dict[str, Any]] = []
    for row in rows:
        bucket = row.bucket
        date_str = bucket.isoformat() if hasattr(bucket, "isoformat") else str(bucket)
        prompt = int(row.prompt_tokens or 0)
        completion = int(row.completion_tokens or 0)
        total = prompt + completion
        points.append({
            "date": date_str,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": total,
            "cost_usd": float(_cost_for_tokens(total)),
        })

    return {
        "granularity": gran,
        "points": points,
    }
