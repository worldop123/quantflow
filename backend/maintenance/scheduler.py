"""维护清理调度器与任务实现。"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import settings
from common.db import AsyncSessionLocal
from common.models import (
    AuditLog,
    DecisionLog,
    KlineRecord,
    NotificationDeliveryLog,
    Order,
)

logger = logging.getLogger(__name__)


# ---------------- 清理任务实现 ----------------


async def _cleanup_klines(session: AsyncSession, retention_days: int) -> dict[str, Any]:
    """清理超过保留期的 K 线数据。

    KlineRecord 用 open_time(毫秒整数)作为时间维度,复合主键
    (exchange/symbol/timeframe/open_time),无单列 id。
    """
    if retention_days <= 0:
        return {"task": "klines", "deleted": 0, "skipped": "retention<=0"}
    cutoff_ms = int((datetime.now(timezone.utc) - timedelta(days=retention_days)).timestamp() * 1000)
    try:
        # 先统计待删除数量(供日志/返回)
        count_result = await session.execute(
            select(func.count()).select_from(KlineRecord).where(KlineRecord.open_time < cutoff_ms)
        )
        count = count_result.scalar() or 0
        if count == 0:
            return {"task": "klines", "deleted": 0}
        # 单次 DELETE(TimescaleDB hypertable 内部按 chunk 批量删除,效率高)
        result = await session.execute(
            delete(KlineRecord)
            .where(KlineRecord.open_time < cutoff_ms)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        deleted = result.rowcount or 0
        return {"task": "klines", "deleted": deleted, "cutoff_ms": cutoff_ms}
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("清理 K 线失败: %s", exc)
        return {"task": "klines", "error": str(exc)}


async def _cleanup_orders(session: AsyncSession, retention_days: int) -> dict[str, Any]:
    """清理超过保留期的订单记录。"""
    if retention_days <= 0:
        return {"task": "orders", "deleted": 0, "skipped": "retention<=0"}
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    try:
        count_result = await session.execute(
            select(func.count(Order.id)).where(Order.created_at < cutoff)
        )
        count = count_result.scalar() or 0
        if count == 0:
            return {"task": "orders", "deleted": 0}
        result = await session.execute(
            delete(Order).where(Order.created_at < cutoff).execution_options(synchronize_session=False)
        )
        await session.commit()
        return {"task": "orders", "deleted": result.rowcount or 0}
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("清理订单失败: %s", exc)
        return {"task": "orders", "error": str(exc)}


async def _cleanup_notification_logs(
    session: AsyncSession, retention_days: int
) -> dict[str, Any]:
    """清理超过保留期的通知投递日志。"""
    if retention_days <= 0:
        return {"task": "notification_logs", "deleted": 0, "skipped": "retention<=0"}
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    try:
        result = await session.execute(
            delete(NotificationDeliveryLog)
            .where(NotificationDeliveryLog.created_at < cutoff)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        return {"task": "notification_logs", "deleted": result.rowcount or 0}
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("清理通知日志失败: %s", exc)
        return {"task": "notification_logs", "error": str(exc)}


async def _cleanup_audit_logs(session: AsyncSession, retention_days: int) -> dict[str, Any]:
    """清理超过保留期的审计日志。"""
    if retention_days <= 0:
        return {"task": "audit_logs", "deleted": 0, "skipped": "retention<=0"}
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    try:
        result = await session.execute(
            delete(AuditLog).where(AuditLog.created_at < cutoff).execution_options(synchronize_session=False)
        )
        await session.commit()
        return {"task": "audit_logs", "deleted": result.rowcount or 0}
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("清理审计日志失败: %s", exc)
        return {"task": "audit_logs", "error": str(exc)}


async def _cleanup_decision_logs(session: AsyncSession, retention_days: int) -> dict[str, Any]:
    """清理超过保留期的 AI 决策日志。"""
    if retention_days <= 0:
        return {"task": "decision_logs", "deleted": 0, "skipped": "retention<=0"}
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    try:
        result = await session.execute(
            delete(DecisionLog)
            .where(DecisionLog.timestamp < cutoff)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        return {"task": "decision_logs", "deleted": result.rowcount or 0}
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("清理决策日志失败: %s", exc)
        return {"task": "decision_logs", "error": str(exc)}


async def _cleanup_redis_cache() -> dict[str, Any]:
    """清理 Redis 已知缓存 key 前缀(不动 KeyStore/Session)。

    清理前缀:
    - market_data:* (行情缓存)
    - ticker:* (实时报价缓存)
    - cache:* (通用缓存)
    - ws:* (WebSocket 状态缓存)
    不动:keystore:* / session:* / auth:* / subscription:*
    """
    try:
        from common.redis_client import get_redis

        redis = get_redis()
        prefixes = ["market_data:", "ticker:", "cache:", "ws:"]
        total_deleted = 0
        for prefix in prefixes:
            # 用 scan_iter 避免 KEYS 阻塞
            keys = []
            async for key in redis.scan_iter(match=f"{prefix}*", count=500):
                keys.append(key)
                if len(keys) >= 1000:
                    await redis.delete(*keys)
                    total_deleted += len(keys)
                    keys = []
            if keys:
                await redis.delete(*keys)
                total_deleted += len(keys)
        return {"task": "redis_cache", "deleted": total_deleted}
    except Exception as exc:  # noqa: BLE001
        logger.warning("清理 Redis 缓存失败: %s", exc)
        return {"task": "redis_cache", "error": str(exc)}


def _cleanup_temp_files() -> dict[str, Any]:
    """清理临时文件(同步,在 to_thread 中调用)。

    清理目录:
    - backend/tmp/* (除 .gitkeep)
    - /tmp/quantflow-* (系统临时目录)
    """
    import glob

    deleted = 0
    errors = 0

    # backend/tmp
    tmp_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "tmp")
    if os.path.isdir(tmp_dir):
        for entry in os.listdir(tmp_dir):
            if entry == ".gitkeep":
                continue
            full_path = os.path.join(tmp_dir, entry)
            try:
                if os.path.isfile(full_path) or os.path.islink(full_path):
                    os.unlink(full_path)
                    deleted += 1
                elif os.path.isdir(full_path):
                    shutil.rmtree(full_path, ignore_errors=True)
                    deleted += 1
            except Exception:  # noqa: BLE001
                errors += 1

    # /tmp/quantflow-*
    for path in glob.glob("/tmp/quantflow-*"):
        try:
            if os.path.isfile(path) or os.path.islink(path):
                os.unlink(path)
                deleted += 1
            elif os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
                deleted += 1
        except Exception:  # noqa: BLE001
            errors += 1

    return {"task": "temp_files", "deleted": deleted, "errors": errors}


# ---------------- 主清理流程 ----------------


async def run_cleanup_now() -> dict[str, Any]:
    """执行一次完整清理流程,返回各任务结果。

    供调度器与 admin API 手动触发共用。
    """
    start = datetime.now(timezone.utc)
    results: list[dict[str, Any]] = []

    async with AsyncSessionLocal() as session:
        # DB 清理任务
        results.append(
            await _cleanup_klines(session, settings.maintenance_kline_retention_days)
        )
        results.append(
            await _cleanup_orders(session, settings.maintenance_order_retention_days)
        )
        results.append(
            await _cleanup_notification_logs(
                session, settings.maintenance_notification_log_retention_days
            )
        )
        results.append(
            await _cleanup_audit_logs(session, settings.maintenance_audit_log_retention_days)
        )
        results.append(
            await _cleanup_decision_logs(session, settings.maintenance_decision_log_retention_days)
        )

    # Redis 缓存清理
    if settings.maintenance_redis_cache_cleanup:
        results.append(await _cleanup_redis_cache())

    # 临时文件清理(同步操作放线程池)
    if settings.maintenance_temp_files_cleanup:
        try:
            temp_result = await asyncio.to_thread(_cleanup_temp_files)
            results.append(temp_result)
        except Exception as exc:  # noqa: BLE001
            results.append({"task": "temp_files", "error": str(exc)})

    elapsed = (datetime.now(timezone.utc) - start).total_seconds()
    summary = {
        "started_at": start.isoformat(),
        "elapsed_sec": round(elapsed, 2),
        "tasks": results,
        "total_deleted": sum(r.get("deleted", 0) for r in results),
    }
    logger.info("维护清理完成 elapsed=%.2fs total_deleted=%d", elapsed, summary["total_deleted"])

    # 发送清理完成通知(非阻塞)
    try:
        from notifications import emit_event

        # 构造任务明细字符串(避免 f-string 嵌套引号问题)
        task_details = ", ".join(
            f"{r.get('task')}={r.get('deleted', r.get('error', 0))}" for r in results
        )
        await emit_event(
            "system.status",
            {
                "title": "定期清理完成",
                "status": "success",
                "detail": (
                    f"清理耗时 {elapsed:.1f}s,共清理 {summary['total_deleted']} 条数据/缓存。"
                    f"任务明细:{task_details}"
                ),
                "suggestion": "如需调整保留期,请在「系统配置 → 维护清理」修改",
                "tenant_id": _get_super_admin_tenant_id(),
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("清理完成通知发送失败(非阻塞): %s", exc)

    return summary


def _get_super_admin_tenant_id() -> str:
    """获取超管租户 ID(用于清理完成通知路由)。

    惰性读 settings,避免启动时 DB 未就绪。
    """
    try:
        from common.config import settings

        # cc-admin 租户的 ID 是固定的(注册时生成)
        # 这里返回空字符串让 emit_event 只记日志不入队(无 tenant_id 时跳过入队)
        return getattr(settings, "admin_tenant_id", "") or ""
    except Exception:  # noqa: BLE001
        return ""


# ---------------- 调度器 ----------------


class MaintenanceScheduler:
    """维护清理调度器(单例)。

    每 5 分钟校验一次是否到达清理时点(默认每日 UTC 03:00)。
    触发后异步执行 run_cleanup_now,异常自愈不中断循环。
    """

    _instance: "MaintenanceScheduler | None" = None
    _task: asyncio.Task[None] | None = None
    _last_trigger: str = ""

    @classmethod
    def get_instance(cls) -> "MaintenanceScheduler":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def is_running(cls) -> bool:
        return (
            cls._instance is not None
            and cls._instance._task is not None
            and not cls._instance._task.done()
        )

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "MaintenanceScheduler 已启动(每日 %02d:%02d UTC 触发)",
            settings.maintenance_run_hour,
            settings.maintenance_run_minute,
        )

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        """主循环:每 5 分钟校验是否到达清理时点。"""
        while True:
            try:
                await asyncio.sleep(300)  # 5 分钟
                await self._check_and_trigger()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("MaintenanceScheduler 循环异常(自愈继续): %s", exc)

    async def _check_and_trigger(self) -> None:
        """检查当前时间是否匹配清理时点,匹配则异步触发。"""
        if not settings.maintenance_enabled:
            return
        now = datetime.now(timezone.utc)
        if (
            now.hour == settings.maintenance_run_hour
            and now.minute == settings.maintenance_run_minute
        ):
            trigger_key = now.strftime("%Y-%m-%d")
            if self._last_trigger != trigger_key:
                self._last_trigger = trigger_key
                # 2026-07-26 CLEAN-16:改用 spawn_background 持强引用,防 GC
                # 导致维护清理任务静默丢失(缓存/旧数据堆积)。
                from common.background_tasks import spawn_background

                spawn_background(run_cleanup_now(), name="maintenance-cleanup")


__all__ = ["MaintenanceScheduler", "run_cleanup_now"]
