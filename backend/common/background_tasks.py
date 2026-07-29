"""后台任务跟踪器(fire-and-forget 但防 GC + 异常可见)。

2026-07-26 CLEAN-16:消除全仓 ``asyncio.create_task`` 不持引用的内存泄漏 +
静默失败。此前多处 fire-and-forget 任务(CPython asyncio 仅在 done 回调里
持弱引用)被事件循环 GC 回收,触发 "Task was destroyed but it is pending!"
警告 + 业务功能静默丢失:

- 交易员自动恢复(``main.py`` lifespan `_resume_one`)→ 交易员卡 DB running
  状态无 worker(用户最痛恨的持久性中断)
- Key 健康扫描(``main.py`` `scan_and_alert`)→ Key 缺口不告警
- Key 热更新(``admin/key_store.py`` `_try_reload`)→ 配置改了不生效
- 审计落库(``security/audit_middleware.py`` `_record_write_audit`)→ 审计记录丢失
- 策略反思(``ai/tradingagents_service/service.py`` `record_strategy_reflection`)
  → 策略记忆不积累
- 维护清理(``maintenance/scheduler.py`` `run_cleanup_now`)→ 缓存/旧数据堆积
- 决策 tick(``scanner/dispatcher.py`` `_run_one_decision_tick`)→ 交易信号丢失

本模块提供 ``spawn_background()``:持强引用 + done 回调自动清理 + 异常兜底日志,
是 ``market_data/bus.py`` CLEAN-12 ``_spawn_background`` 的通用版,全仓复用消除重复。

用法::

    from common.background_tasks import spawn_background

    spawn_background(some_coro(), name="some-task")

应用停机时可选调用 ``wait_all()`` 等待未完成任务完成(超时强退防卡死)。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

# 全局后台任务集(持强引用防 GC)。done 回调自动 discard,不会无限增长。
_bg_tasks: set[asyncio.Task[Any]] = set()


def spawn_background(
    coro: Coroutine[Any, Any, T],
    *,
    name: str | None = None,
    log_exception: bool = True,
) -> asyncio.Task[T]:
    """创建一个 fire-and-forget 后台任务,持强引用防 GC。

    - 自动加入全局任务集(持强引用,防 CPython asyncio 弱引用被 GC 回收)
    - done 回调自动从集合移除(避免集合无限增长)
    - 异常自动记 ``logger.exception``(避免向上泄漏到事件循环默认 handler 刷屏
      "Task exception was never retrieved")
    - ``CancelledError`` 默认吞掉(fire-and-forget 任务在停机时被取消是正常的)

    参数:
        coro: 要执行的协程
        name: 任务名(便于排查,传给 ``asyncio.create_task`` 的 name=)
        log_exception: 是否记录异常(默认 True;设 False 则完全静默,慎用)

    返回:
        创建的 ``asyncio.Task``。调用方通常无需持有返回值(本函数已持强引用),
        但若需要 await / cancel 可使用返回值。
    """
    task: asyncio.Task[T] = (
        asyncio.create_task(coro, name=name) if name else asyncio.create_task(coro)
    )
    _bg_tasks.add(task)

    def _on_done(t: asyncio.Task[Any]) -> None:
        _bg_tasks.discard(t)
        if t.cancelled():
            return  # fire-and-forget 任务被取消是正常停机路径,不记日志
        exc = t.exception()
        if exc is not None and log_exception:
            logger.error(
                "[bg-task] %s 异常退出: %s: %s",
                t.get_name() if t.get_name() else "unnamed",
                type(exc).__name__,
                exc,
                exc_info=exc,
            )

    task.add_done_callback(_on_done)
    return task


async def wait_all(timeout: float = 5.0) -> None:
    """等待所有后台任务完成(应用停机时调用,超时强退防卡死)。

    与 ``market_data/bus.py.stop()`` 的 ``asyncio.wait_for(gather(*_bg_tasks), timeout=5.0)``
    同款语义,作为应用级 lifespan teardown 的兜底:确保容器重启时正在写入的
    审计 / 反思 / 持久化任务有机会完成,避免数据缺口。
    """
    if not _bg_tasks:
        return
    tasks = list(_bg_tasks)
    try:
        await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        # 超时仍有未完成任务,强制退出;记录任务名便于排查哪个任务卡住
        pending_names = [t.get_name() or "unnamed" for t in tasks if not t.done()]
        logger.warning(
            "[bg-task] 等待 %d 个后台任务超时(%.0fs),强制退出;未完成: %s",
            len(pending_names),
            timeout,
            pending_names,
        )


def pending_count() -> int:
    """当前未完成的后台任务数(监控 / 调试用)。"""
    return sum(1 for t in _bg_tasks if not t.done())


def pending_names() -> list[str]:
    """当前未完成的后台任务名(监控 / 调试用)。"""
    return [t.get_name() or "unnamed" for t in _bg_tasks if not t.done()]


__all__ = ["spawn_background", "wait_all", "pending_count", "pending_names"]
