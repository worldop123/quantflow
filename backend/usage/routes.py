"""Token 用量查询路由(SC-12)。

路由前缀 ``/api/v1/tokens``(由 ``main.py`` 挂载):
- GET /usage   Token 用量总览(总 token / 成本 / 调用数 / 成功率 / 各模型明细)
- GET /trend   Token 消耗趋势(按天/周/月聚合历史日志)
- GET /models  各模型调用量明细(成功率 / 限流 / 延迟)

数据来源:
- ``aggregator.get_usage_aggregate``:解析 prometheus 实时累计指标;
- ``aggregator.get_trend``:聚合 ``llm_call_logs`` 表历史增量日志(recorder 后台持久化);
- ``aggregator.get_models_breakdown``:优先 prometheus 实时,无指标时回退 DB。

非侵入式:仅读取 ``ai/agents/metrics.py`` 已写入的 prometheus 指标,
不修改受保护的 ``ai/agents/model_router.py``。

所有路由需 JWT 鉴权 + 租户上下文(任意租户内角色可读自己的用量看板,
super_admin 自动放行)。用量数据为系统级聚合(非租户隔离),当前实现
返回全局聚合;后续可按 tenant_id 过滤(指标需先补 tenant 标签)。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query

from common.models import Role, User
from saas.dependencies import require_role
from usage.aggregator import (
    get_models_breakdown,
    get_trend,
    get_usage_aggregate,
)

logger = logging.getLogger(__name__)

tokens_router = APIRouter()

# 任意已认证租户用户可查看用量看板(super_admin 自动放行)
_READER = require_role(Role.viewer, Role.trader, Role.risk, Role.tenant_admin)


def _parse_dt(value: str | None) -> datetime | None:
    """解析 ISO 8601 时间字符串为带时区 datetime;空值返回 None。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


@tokens_router.get("/usage")
async def get_usage(
    start: str | None = Query(None, description="起始时间(ISO 8601,可选)"),
    end: str | None = Query(None, description="结束时间(ISO 8601,可选)"),
    # granularity 前端会传,但总览为实时累计不支持按粒度回溯,仅做兼容占位
    granularity: str | None = Query(
        None, description="粒度(兼容占位,总览为实时累计不按粒度回溯)", deprecated=True
    ),
    user: User = Depends(_READER),
) -> dict[str, Any]:
    """Token 用量总览:实时累计总量 + 各模型明细。

    返回结构与前端 ``TokenUsageResponse`` 对齐:
    ``total_tokens / total_cost_usd / total_calls / success_rate /
    rate_limited / avg_latency_ms / by_model[]``。
    """
    start_dt = _parse_dt(start)
    end_dt = _parse_dt(end)
    return await get_usage_aggregate(start=start_dt, end=end_dt)


@tokens_router.get("/trend")
async def get_trend_route(
    granularity: str = Query("day", description="聚合粒度:day/week/month"),
    start: str | None = Query(None, description="起始时间(ISO 8601,默认最近 30 天)"),
    end: str | None = Query(None, description="结束时间(ISO 8601,默认当前)"),
    user: User = Depends(_READER),
) -> dict[str, Any]:
    """Token 消耗趋势:按天/周/月聚合 ``llm_call_logs`` 历史增量日志。

    返回结构与前端 ``TokenTrendResponse`` 对齐:
    ``granularity / points[{date,prompt_tokens,completion_tokens,total_tokens,cost_usd}]``。
    ``baseline`` / ``optimized`` 优化前后对比暂不提供(需基线数据,前端容错处理)。
    """
    start_dt = _parse_dt(start)
    end_dt = _parse_dt(end)
    return await get_trend(
        granularity=granularity, start=start_dt, end=end_dt
    )


@tokens_router.get("/models")
async def get_models(
    start: str | None = Query(None, description="起始时间(ISO 8601,可选)"),
    end: str | None = Query(None, description="结束时间(ISO 8601,可选)"),
    user: User = Depends(_READER),
) -> list[dict[str, Any]]:
    """各模型调用量明细:成功率 / 限流次数 / 平均延迟 / 成本。

    优先用 prometheus 实时累计;无指标时回退查 DB 历史日志聚合。
    返回结构与前端 ``ModelUsageItem[]`` 对齐。
    """
    start_dt = _parse_dt(start)
    end_dt = _parse_dt(end)
    return await get_models_breakdown(start=start_dt, end=end_dt)
