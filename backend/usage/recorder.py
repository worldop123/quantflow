"""LLM 用量记录器:后台任务定期快照 prometheus 累计指标,持久化增量到 DB。

工作机制:
1. 每隔 ``settings.usage_recorder_interval_sec``(默认 60s)读取 prometheus 快照;
2. 按 (model, task_type, status) 计算与上次快照的增量;
3. 增量写入 ``llm_call_logs`` 表(每组合一行);
4. 更新"上次快照"基线。

计数器重置处理:prometheus Counter 在进程重启后归零,若 current < baseline,
视作重置,该周期记录 current 全量(而非负增量)。

非侵入式:不修改 ``ai/agents/model_router.py``,仅读取 ``metrics`` 已写入的指标。
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any

from common.config import settings
from common.db import AsyncSessionLocal
from common.models import LLMCallLog

from usage.aggregator import _cost_for_tokens, _LABEL_RE, _parse_labels
from ai.agents.metrics import get_metrics_snapshot

logger = logging.getLogger(__name__)

# 上次快照基线:{(model, task_type, status): calls, model: {prompt, completion, lat_sum, lat_count, ratelimited}}
# 模块级单例,进程内持久(重启归零,触发重置处理)
_last_snapshot: dict[str, Any] = {}


def _read_flat_snapshot() -> dict[tuple[str, str, str], dict[str, float]]:
    """读取 prometheus 快照,按 (model, task_type, status) 聚合为扁平增量单元。

    返回 ``{(model, task_type, status): {calls, prompt_tokens, completion_tokens,
    latency_sum, latency_count, ratelimited}}``。
    """
    try:
        snapshot = get_metrics_snapshot()
    except Exception as exc:  # noqa: BLE001
        logger.warning("recorder 读取 prometheus 快照失败: %s", exc)
        return {}

    units: dict[tuple[str, str, str], dict[str, float]] = defaultdict(
        lambda: {
            "calls": 0.0,
            "prompt_tokens": 0.0,
            "completion_tokens": 0.0,
            "latency_sum": 0.0,
            "latency_count": 0.0,
            "ratelimited": 0.0,
        }
    )
    # token / latency / ratelimit 按 model 汇总(无 task_type/status 标签),
    # 摊到该 model 的 success 状态行(最常见的状态),避免丢失。
    model_extras: dict[str, dict[str, float]] = defaultdict(
        lambda: {"prompt_tokens": 0.0, "completion_tokens": 0.0,
                 "latency_sum": 0.0, "latency_count": 0.0, "ratelimited": 0.0}
    )

    for key, value in snapshot.items():
        match = _LABEL_RE.match(key)
        if not match:
            continue
        metric_name, label_str = match.group(1), match.group(2)
        labels = _parse_labels(label_str)
        model = labels.get("model", "unknown")
        val = float(value)

        if metric_name == "llm_calls_total":
            task_type = labels.get("task_type", "")
            status = labels.get("status", "success")
            units[(model, task_type, status)]["calls"] += val
        elif metric_name == "llm_tokens_total":
            ttype = labels.get("type", "")
            if ttype == "prompt":
                model_extras[model]["prompt_tokens"] += val
            elif ttype == "completion":
                model_extras[model]["completion_tokens"] += val
        elif metric_name == "llm_latency_ms_sum":
            model_extras[model]["latency_sum"] += val
        elif metric_name == "llm_latency_ms_count":
            model_extras[model]["latency_count"] += val
        elif metric_name == "llm_ratelimit_total":
            model_extras[model]["ratelimited"] += val

    # 将 model 级 token/latency/ratelimited 摊到该 model 的 calls 行
    for (model, task_type, status), unit in units.items():
        extras = model_extras.get(model)
        if extras:
            unit["prompt_tokens"] = extras["prompt_tokens"]
            unit["completion_tokens"] = extras["completion_tokens"]
            unit["latency_sum"] = extras["latency_sum"]
            unit["latency_count"] = extras["latency_count"]
            unit["ratelimited"] = extras["ratelimited"]

    return dict(units)


def _compute_deltas(current: dict[tuple[str, str, str], dict[str, float]]) -> list[dict[str, Any]]:
    """计算与上次基线的增量,返回待写入行列表;同时更新基线。

    计数器重置(current < baseline)时,该字段记 current 全量。
    """
    global _last_snapshot
    last = _last_snapshot
    rows: list[dict[str, Any]] = []

    # 合并当前与基线的全部 key(基线中有但当前无的 → 该周期无增量,跳过)
    all_keys = set(current.keys()) | set(last.keys())

    new_baseline: dict[tuple[str, str, str], dict[str, float]] = {}

    for key in all_keys:
        cur = current.get(key)
        if cur is None:
            # 当前快照无此组合(可能未再调用),保留基线不写行
            new_baseline[key] = last[key]
            continue

        prev = last.get(key, {})
        # 计算增量(处理重置:cur < prev 时取 cur)
        calls_delta = cur["calls"] - prev.get("calls", 0.0)
        if calls_delta < 0:
            calls_delta = cur["calls"]
        prompt_delta = cur["prompt_tokens"] - prev.get("prompt_tokens", 0.0)
        if prompt_delta < 0:
            prompt_delta = cur["prompt_tokens"]
        completion_delta = cur["completion_tokens"] - prev.get("completion_tokens", 0.0)
        if completion_delta < 0:
            completion_delta = cur["completion_tokens"]
        ratelimited_delta = cur["ratelimited"] - prev.get("ratelimited", 0.0)
        if ratelimited_delta < 0:
            ratelimited_delta = cur["ratelimited"]

        # 延迟增量(直方图 sum/count)
        lat_sum_delta = cur["latency_sum"] - prev.get("latency_sum", 0.0)
        lat_count_delta = cur["latency_count"] - prev.get("latency_count", 0.0)
        if lat_sum_delta < 0 or lat_count_delta < 0:
            lat_sum_delta = cur["latency_sum"]
            lat_count_delta = cur["latency_count"]
        avg_lat = int(lat_sum_delta / lat_count_delta) if lat_count_delta > 0 else 0

        new_baseline[key] = dict(cur)

        # 仅在有实际调用增量时写行(避免堆叠全零行)
        if calls_delta <= 0 and prompt_delta <= 0 and completion_delta <= 0 and ratelimited_delta <= 0:
            continue

        model, task_type, status = key
        total_tokens = int(prompt_delta) + int(completion_delta)
        rows.append({
            "model": model,
            "task_type": task_type,
            "status": status,
            "calls": int(calls_delta),
            "prompt_tokens": int(prompt_delta),
            "completion_tokens": int(completion_delta),
            "avg_latency_ms": avg_lat,
            "ratelimited": int(ratelimited_delta),
            "cost_usd": _cost_for_tokens(total_tokens),
        })

    _last_snapshot = new_baseline
    return rows


async def _persist_rows(rows: list[dict[str, Any]]) -> None:
    """批量写入增量行到 llm_call_logs。"""
    if not rows:
        return
    try:
        async with AsyncSessionLocal() as session:
            for row in rows:
                session.add(LLMCallLog(**row))
            await session.commit()
        logger.debug("usage recorder 写入 %d 条增量日志", len(rows))
    except Exception as exc:  # noqa: BLE001 - 写入失败不阻断下一周期
        logger.warning("usage recorder 持久化增量失败: %s", exc)


async def persist_metrics_loop() -> None:
    """用量记录后台循环:周期快照 prometheus,计算增量持久化到 DB。

    异常自愈:单次快照/计算/写入失败仅日志,不退出循环。
    通过取消 asyncio.Task 停止(随事件循环生命周期)。
    """
    interval = max(10, settings.usage_recorder_interval_sec)
    logger.info("usage recorder 已启动,快照间隔 %ss", interval)
    # 首次快照:建立基线,不写行(避免启动瞬间写入全量累计值)
    try:
        _read_flat_snapshot()  # 预热(结果存入 _last_snapshot 由 _compute_deltas 处理)
        current = _read_flat_snapshot()
        _compute_deltas(current)  # 首次建立基线,无增量行
    except Exception as exc:  # noqa: BLE001
        logger.warning("usage recorder 首次基线建立失败: %s", exc)

    while True:
        try:
            await asyncio.sleep(interval)
            current = _read_flat_snapshot()
            rows = _compute_deltas(current)
            await _persist_rows(rows)
        except asyncio.CancelledError:
            logger.info("usage recorder 已停止")
            raise
        except Exception as exc:  # noqa: BLE001 - 单次异常不退出循环
            logger.warning("usage recorder 单次快照失败(将继续重试): %s", exc)


__all__ = ["persist_metrics_loop"]
