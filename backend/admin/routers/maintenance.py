"""维护清理管理路由 — QF-S8-2026(2026-07-26)。

提供管理员手动触发清理 + 查询清理配置/状态。
挂载到 ``/api/v1/admin/maintenance`` 前缀(由 admin_router 聚合)。

端点:
- ``POST /maintenance/run``:手动触发一次完整清理,返回各任务结果
- ``GET  /maintenance/config``:查询当前清理配置(保留天数/触发时点/开关)
- ``GET  /maintenance/status``:查询调度器运行状态(是否启动/上次触发时间)
- ``POST /maintenance/reports/{type}/trigger``:手动触发一份报告(hourly/daily/weekly/monthly)
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from admin.dependencies import require_admin
from common.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/maintenance", tags=["admin-maintenance"])


# ---------------- 响应模型 ----------------


class MaintenanceConfigResponse(BaseModel):
    """清理配置响应(从 settings 投影)。"""

    maintenance_enabled: bool
    maintenance_run_hour: int
    maintenance_run_minute: int
    maintenance_kline_retention_days: int
    maintenance_order_retention_days: int
    maintenance_notification_log_retention_days: int
    maintenance_audit_log_retention_days: int
    maintenance_decision_log_retention_days: int
    maintenance_redis_cache_cleanup: bool
    maintenance_temp_files_cleanup: bool


class MaintenanceStatusResponse(BaseModel):
    """调度器运行状态。"""

    scheduler_running: bool
    last_trigger: str


class MaintenanceRunResponse(BaseModel):
    """手动触发清理结果。"""

    started_at: str
    elapsed_sec: float
    total_deleted: int
    tasks: list[dict[str, Any]]


class ReportTriggerRequest(BaseModel):
    """手动触发报告请求(可选指定租户)。"""

    tenant_id: str | None = None
    tenant_name: str = "全局"


class ReportTriggerResponse(BaseModel):
    """手动触发报告结果。"""

    title: str
    body: str
    metrics: dict[str, Any]


# ---------------- 端点 ----------------


@router.get("/config", response_model=MaintenanceConfigResponse)
async def get_maintenance_config(
    _: Any = Depends(require_admin),
) -> MaintenanceConfigResponse:
    """查询当前维护清理配置。"""
    return MaintenanceConfigResponse(
        maintenance_enabled=settings.maintenance_enabled,
        maintenance_run_hour=settings.maintenance_run_hour,
        maintenance_run_minute=settings.maintenance_run_minute,
        maintenance_kline_retention_days=settings.maintenance_kline_retention_days,
        maintenance_order_retention_days=settings.maintenance_order_retention_days,
        maintenance_notification_log_retention_days=settings.maintenance_notification_log_retention_days,
        maintenance_audit_log_retention_days=settings.maintenance_audit_log_retention_days,
        maintenance_decision_log_retention_days=settings.maintenance_decision_log_retention_days,
        maintenance_redis_cache_cleanup=settings.maintenance_redis_cache_cleanup,
        maintenance_temp_files_cleanup=settings.maintenance_temp_files_cleanup,
    )


@router.get("/status", response_model=MaintenanceStatusResponse)
async def get_maintenance_status(
    _: Any = Depends(require_admin),
) -> MaintenanceStatusResponse:
    """查询调度器运行状态。"""
    from maintenance.scheduler import MaintenanceScheduler

    inst = MaintenanceScheduler.get_instance()
    return MaintenanceStatusResponse(
        scheduler_running=MaintenanceScheduler.is_running(),
        last_trigger=inst._last_trigger,
    )


@router.post("/run", response_model=MaintenanceRunResponse)
async def run_maintenance_now(
    _: Any = Depends(require_admin),
) -> MaintenanceRunResponse:
    """手动触发一次完整清理流程。

    清理 K 线/订单/通知日志/审计日志/决策日志/Redis 缓存/临时文件,
    返回各任务结果。供管理员在后台手动清理,无需等定时触发。
    """
    from maintenance.scheduler import run_cleanup_now

    try:
        result = await run_cleanup_now()
        return MaintenanceRunResponse(
            started_at=result["started_at"],
            elapsed_sec=result["elapsed_sec"],
            total_deleted=result["total_deleted"],
            tasks=result["tasks"],
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("手动触发清理失败")
        raise HTTPException(status_code=500, detail=f"清理失败: {exc}") from exc


# ---------------- 报告手动触发 ----------------

ReportType = Literal["hourly", "daily", "weekly", "monthly"]


@router.post("/reports/{report_type}/trigger", response_model=ReportTriggerResponse)
async def trigger_report(
    report_type: ReportType,
    body: ReportTriggerRequest | None = None,
    _: Any = Depends(require_admin),
) -> ReportTriggerResponse:
    """手动触发一份报告(hourly/daily/weekly/monthly)。

    供管理员在后台手动生成报告预览,不等待定时触发。
    """
    from notifications.reports import generate_and_send_report

    tenant_id = None
    if body and body.tenant_id:
        try:
            import uuid

            tenant_id = uuid.UUID(body.tenant_id)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="tenant_id 格式无效") from None

    tenant_name = body.tenant_name if body else "全局"

    try:
        result = await generate_and_send_report(report_type, tenant_id, tenant_name)
        return ReportTriggerResponse(
            title=result["title"],
            body=result["body"],
            metrics=result["metrics"],
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("手动触发报告失败 type=%s", report_type)
        raise HTTPException(status_code=500, detail=f"报告生成失败: {exc}") from exc


__all__ = ["router"]
