"""管理员服务状态机路由 — solo-005 S-1(2026-07-27)。

提供 20 个后台服务(飞书/TG IM + 18 其他服务)的统一状态查询与控制。

挂载到 ``/api/v1/admin/service-states`` 前缀(由 ``admin/routes.py`` 聚合)。
全部端点需 ``require_admin``(super_admin)。

端点:
- ``GET  /service-states``:列出所有服务状态(按分类分组)
- ``GET  /service-states/{service_id}``:查询单个服务详情
- ``POST /service-states/{service_id}/start``:启动服务(仅 controllable=True)
- ``POST /service-states/{service_id}/stop``:停止服务(仅 controllable=True)
- ``POST /service-states/{service_id}/restart``:重启服务(仅 controllable=True)

设计依据:
- 用户需求:"后台管理增加一个状态机,可以看飞书机器人或者telegram机器人双向im的
  启动关闭状态也可以设置然后其他的所有相关的状态你也帮我加上去"
- 飞书/TG IM 是用户明确要求的核心,排在列表最前
- 其他 18 服务同步纳入,统一管理,避免"只做用户提的,遗漏同类"
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from admin.dependencies import require_admin
from admin.service_state import ServiceStateRegistry, get_service_state_registry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/service-states", tags=["admin-service-states"])

# 鉴权依赖(require_admin 已包含 super_admin 校验)。
# FIX solo-005(2026-07-27):dependencies=[] 需传入 Depends() 实例而非裸函数,
# 否则 FastAPI 启动时报 AttributeError: 'function' object has no attribute 'dependency',
# 导致整个后端无法启动、交易系统中断。
_admin_dep = Depends(require_admin)


# ---------------- 响应模型 ----------------


class ServiceStateResponse(BaseModel):
    """单个服务状态响应。"""

    service_id: str
    name: str
    category: str
    state: str
    controllable: bool
    detail: str = ""
    metrics: dict[str, Any] = {}
    last_updated: str = ""
    module: str = ""


class ServiceStateListResponse(BaseModel):
    """服务状态列表响应(按分类分组)。"""

    total: int
    by_category: dict[str, list[dict[str, Any]]]
    # 汇总统计
    summary: dict[str, int]


class ServiceControlResponse(BaseModel):
    """服务控制操作响应。"""

    service_id: str
    action: str  # start/stop/restart
    supported: bool
    message: str
    new_state: str = ""


# ---------------- 端点 ----------------


@router.get("", response_model=ServiceStateListResponse, dependencies=[_admin_dep])
async def list_service_states() -> ServiceStateListResponse:
    """列出所有服务状态(按分类分组)。

    返回结构:
    - total:服务总数
    - by_category:按 category 分组的服务列表
    - summary:各状态计数(running/stopped/error/degraded/unknown)
    """
    registry = get_service_state_registry()
    all_states = registry.list_all()
    by_category: dict[str, list[dict[str, Any]]] = {}
    summary: dict[str, int] = {
        "running": 0,
        "stopped": 0,
        "error": 0,
        "degraded": 0,
        "starting": 0,
        "unknown": 0,
    }
    for info in all_states:
        cat = info.category.value
        by_category.setdefault(cat, []).append(info.to_dict())
        summary[info.state.value] = summary.get(info.state.value, 0) + 1
    return ServiceStateListResponse(
        total=len(all_states),
        by_category=by_category,
        summary=summary,
    )


@router.get(
    "/{service_id}",
    response_model=ServiceStateResponse,
    dependencies=[_admin_dep],
)
async def get_service_state(service_id: str) -> ServiceStateResponse:
    """查询单个服务详情。"""
    registry = get_service_state_registry()
    info = registry.get(service_id)
    if info is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未知服务 ID: {service_id}",
        )
    d = info.to_dict()
    return ServiceStateResponse(**d)


@router.post(
    "/{service_id}/start",
    response_model=ServiceControlResponse,
    dependencies=[_admin_dep],
)
async def start_service(service_id: str) -> ServiceControlResponse:
    """启动服务(仅 controllable=True 的服务支持)。"""
    registry = get_service_state_registry()
    if registry.get(service_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未知服务 ID: {service_id}",
        )
    result = await registry.start(service_id)
    new_state = ""
    if result.get("supported"):
        info = registry.get(service_id)
        if info:
            new_state = info.state.value
    return ServiceControlResponse(
        service_id=service_id,
        action="start",
        supported=result.get("supported", False),
        message=result.get("message", ""),
        new_state=new_state,
    )


@router.post(
    "/{service_id}/stop",
    response_model=ServiceControlResponse,
    dependencies=[_admin_dep],
)
async def stop_service(service_id: str) -> ServiceControlResponse:
    """停止服务(仅 controllable=True 的服务支持)。"""
    registry = get_service_state_registry()
    if registry.get(service_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未知服务 ID: {service_id}",
        )
    result = await registry.stop(service_id)
    new_state = ""
    if result.get("supported"):
        info = registry.get(service_id)
        if info:
            new_state = info.state.value
    return ServiceControlResponse(
        service_id=service_id,
        action="stop",
        supported=result.get("supported", False),
        message=result.get("message", ""),
        new_state=new_state,
    )


@router.post(
    "/{service_id}/restart",
    response_model=ServiceControlResponse,
    dependencies=[_admin_dep],
)
async def restart_service(service_id: str) -> ServiceControlResponse:
    """重启服务(仅 controllable=True 的服务支持)。"""
    registry = get_service_state_registry()
    if registry.get(service_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未知服务 ID: {service_id}",
        )
    result = await registry.restart(service_id)
    new_state = ""
    if result.get("supported"):
        info = registry.get(service_id)
        if info:
            new_state = info.state.value
    return ServiceControlResponse(
        service_id=service_id,
        action="restart",
        supported=result.get("supported", False),
        message=result.get("message", ""),
        new_state=new_state,
    )
