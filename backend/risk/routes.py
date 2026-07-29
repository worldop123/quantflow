"""风控路由:配置管理 / 审计日志 / 熔断重置(11.4)。

路由前缀由 ``main.py`` 挂载到 ``/api/v1/risk``:
- GET  /config/{tenant_id}         读取风控配置(租户级 + 交易员级覆盖)
- PUT  /config/{tenant_id}         更新风控配置
- GET  /audit                      风控审计日志(分页)
- POST /circuit-breaker/{tenant_id}/reset  手动重置熔断

权限:risk / tenant_admin 角色可读写配置与重置熔断;viewer 只读。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_db
from common.models import AuditLog, RiskConfig, Role, User
from common.rls import set_tenant_id
from risk.engine import (
    DEFAULT_RISK_CONFIG,
    CircuitBreaker,
)
from risk.profiles import (
    get_profile,
    is_valid_profile,
    list_profiles,
)
from saas.dependencies import require_role

risk_router = APIRouter()


# ---------------- schemas ----------------


class RiskConfigRead(BaseModel):
    """风控配置响应。"""

    tenant_id: uuid.UUID
    trader_id: uuid.UUID | None = None
    config: dict[str, Any]
    is_active: bool
    updated_at: datetime


class RiskConfigWrite(BaseModel):
    """风控配置写入。

    ``trader_id`` 为空表示租户级默认配置;非空表示交易员级覆盖。
    ``config`` 结构见 ``DEFAULT_RISK_CONFIG``。
    """

    trader_id: uuid.UUID | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True


class AuditLogRead(BaseModel):
    """审计日志条目。"""

    id: uuid.UUID
    action: str
    resource_type: str | None = None
    resource_id: str | None = None
    detail: dict[str, Any]
    ip: str | None = None
    created_at: datetime


class CircuitBreakerStateRead(BaseModel):
    """熔断状态响应。"""

    tenant_id: uuid.UUID
    state: str
    tripped_at: float | None = None
    reason: str = ""
    cooldown_sec: int = 300


# ---------------- 辅助:写入审计日志 ----------------


async def _write_audit(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    action: str,
    detail: dict[str, Any],
    resource_id: str | None = None,
    request: Request | None = None,
) -> None:
    """写入风控审计日志(action 前缀 ``risk.``)。"""
    ip = None
    if request is not None and request.client is not None:
        ip = request.client.host
    session.add(
        AuditLog(
            tenant_id=tenant_id,
            user_id=user_id,
            action=action,
            resource_type="risk_config",
            resource_id=resource_id,
            detail=detail,
            ip=ip,
        )
    )


# ---------------- 配置接口 ----------------


@risk_router.get(
    "/config/{tenant_id}",
    response_model=list[RiskConfigRead],
)
async def get_risk_config(
    tenant_id: uuid.UUID,
    user: User = Depends(require_role(Role.tenant_admin, Role.risk, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> list[RiskConfigRead]:
    """读取租户风控配置(含租户级 + 各交易员级覆盖)。"""
    await set_tenant_id(session, user.tenant_id)
    if user.tenant_id != tenant_id and user.role != Role.tenant_admin:
        # 跨租户访问仅租户管理员(实际生产由 RLS 兜底)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权访问该租户配置")
    result = await session.execute(
        select(RiskConfig)
        .where(RiskConfig.tenant_id == tenant_id, RiskConfig.is_active.is_(True))
        .order_by(RiskConfig.trader_id.asc())
    )
    configs = result.scalars().all()
    if not configs:
        # 无配置时返回默认配置占位(不入库)
        return [
            RiskConfigRead(
                tenant_id=tenant_id,
                trader_id=None,
                config=dict(DEFAULT_RISK_CONFIG),
                is_active=True,
                updated_at=datetime.now(timezone.utc),
            )
        ]
    return [RiskConfigRead.model_validate(c) for c in configs]


@risk_router.put(
    "/config/{tenant_id}",
    response_model=RiskConfigRead,
)
async def put_risk_config(
    tenant_id: uuid.UUID,
    payload: RiskConfigWrite,
    request: Request,
    user: User = Depends(require_role(Role.tenant_admin, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> RiskConfigRead:
    """更新(或创建)风控配置。``trader_id`` 区分租户级 / 交易员级。"""
    await set_tenant_id(session, user.tenant_id)
    if user.tenant_id != tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权修改该租户配置")

    # 查找现有配置(租户级 trader_id IS NULL,或指定交易员级)
    if payload.trader_id is None:
        stmt = select(RiskConfig).where(
            RiskConfig.tenant_id == tenant_id, RiskConfig.trader_id.is_(None)
        )
    else:
        stmt = select(RiskConfig).where(
            RiskConfig.tenant_id == tenant_id,
            RiskConfig.trader_id == payload.trader_id,
        )
    result = await session.execute(stmt)
    cfg = result.scalar_one_or_none()

    old_config: dict[str, Any] = {}
    if cfg is None:
        cfg = RiskConfig(
            tenant_id=tenant_id,
            trader_id=payload.trader_id,
            config=payload.config,
            is_active=payload.is_active,
        )
        session.add(cfg)
    else:
        old_config = dict(cfg.config or {})
        cfg.config = payload.config
        cfg.is_active = payload.is_active
    await session.flush()
    await _write_audit(
        session,
        tenant_id,
        user.id,
        "risk.config.update",
        {"old": old_config, "new": payload.config, "trader_id": str(payload.trader_id) if payload.trader_id else None},
        resource_id=str(cfg.id),
        request=request,
    )
    await session.refresh(cfg)
    return RiskConfigRead.model_validate(cfg)


# ---------------- 审计日志 ----------------


@risk_router.get("/audit", response_model=list[AuditLogRead])
async def get_risk_audit(
    user: User = Depends(require_role(Role.tenant_admin, Role.risk, Role.viewer)),
    session: AsyncSession = Depends(get_db),
    tenant_id: uuid.UUID | None = Query(None, description="按租户过滤(管理员)"),
    action_prefix: str = Query("risk", description="action 前缀过滤"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[AuditLogRead]:
    """查询风控相关审计日志(默认 action 以 ``risk`` 开头)。"""
    await set_tenant_id(session, user.tenant_id)
    # 普通用户仅能看自己租户;管理员可指定 tenant_id
    target_tenant = tenant_id if (user.role == Role.tenant_admin and tenant_id is not None) else user.tenant_id
    stmt = (
        select(AuditLog)
        .where(AuditLog.tenant_id == target_tenant)
        .where(AuditLog.action.like(f"{action_prefix}%"))
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await session.execute(stmt)
    return [AuditLogRead.model_validate(a) for a in result.scalars().all()]


# ---------------- 熔断重置 ----------------


@risk_router.post(
    "/circuit-breaker/{tenant_id}/reset",
    response_model=CircuitBreakerStateRead,
)
async def reset_circuit_breaker(
    tenant_id: uuid.UUID,
    request: Request,
    user: User = Depends(require_role(Role.tenant_admin, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> CircuitBreakerStateRead:
    """手动重置租户熔断器(状态置 closed)。"""
    await set_tenant_id(session, user.tenant_id)
    if user.tenant_id != tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权重置该租户熔断")
    cb = CircuitBreaker(tenant_id)
    await cb.reset()
    await _write_audit(
        session,
        tenant_id,
        user.id,
        "risk.circuit_breaker.reset",
        {"tenant_id": str(tenant_id)},
        request=request,
    )
    snap = await cb.get_state()
    return CircuitBreakerStateRead(
        tenant_id=tenant_id,
        state=snap.state.value,
        tripped_at=snap.tripped_at,
        reason=snap.reason,
        cooldown_sec=snap.cooldown_sec,
    )


@risk_router.get(
    "/circuit-breaker/{tenant_id}",
    response_model=CircuitBreakerStateRead,
)
async def get_circuit_breaker_state(
    tenant_id: uuid.UUID,
    user: User = Depends(require_role(Role.tenant_admin, Role.risk, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> CircuitBreakerStateRead:
    """查询租户熔断器当前状态。"""
    await set_tenant_id(session, user.tenant_id)
    if user.tenant_id != tenant_id and user.role != Role.tenant_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权查看该租户熔断")
    cb = CircuitBreaker(tenant_id)
    snap = await cb.get_state()
    return CircuitBreakerStateRead(
        tenant_id=tenant_id,
        state=snap.state.value,
        tripped_at=snap.tripped_at,
        reason=snap.reason,
        cooldown_sec=snap.cooldown_sec,
    )


# ---------------- 风控预设(SD-2:保守 / 平衡 / 激进三档)----------------
# 依据:.trae/knowledge-base/系统默认内容研究与补充规划.md 第 3.2 节
# 用户层:GET /profiles 浏览 + POST /config/{tenant_id}/apply-profile 一键应用
# 管理员层:阈值维护由 SC-9 在 /admin/risk-profiles 补齐(后续)


class RiskProfileRead(BaseModel):
    """风控预设响应(含元数据 + 配置)。"""

    name: str
    meta: dict[str, str]
    config: dict[str, Any]


class ApplyProfileRequest(BaseModel):
    """应用预设请求。

    ``trader_id`` 为空表示应用到租户级默认配置;非空表示应用到指定交易员级覆盖。
    应用后写入 ``RiskConfig`` 表,后续可再 ``PUT /config`` 自定义调整。
    """

    profile_name: str = Field(..., description="预设名:conservative / balanced / aggressive")
    trader_id: uuid.UUID | None = Field(None, description="可选:应用到指定交易员;空=租户级默认")


@risk_router.get("/profiles", response_model=list[RiskProfileRead])
async def list_risk_profiles(
    user: User = Depends(require_role(Role.tenant_admin, Role.risk, Role.viewer)),
) -> list[RiskProfileRead]:
    """列出全部风控预设(保守 / 平衡 / 激进),供前端一键选择。

    无需租户上下文(预设为系统级模板,所有租户共享)。
    """
    return [RiskProfileRead(name=p["name"], meta=p["meta"], config=p["config"]) for p in list_profiles()]


@risk_router.post(
    "/config/{tenant_id}/apply-profile",
    response_model=RiskConfigRead,
)
async def apply_risk_profile(
    tenant_id: uuid.UUID,
    payload: ApplyProfileRequest,
    request: Request,
    user: User = Depends(require_role(Role.tenant_admin, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> RiskConfigRead:
    """一键应用风控预设到租户 / 交易员。

    流程:
    1. 校验 ``profile_name`` 合法(conservative / balanced / aggressive);
    2. 查找现有 ``RiskConfig``(租户级 trader_id IS NULL,或指定交易员级);
    3. 写入预设配置(覆盖现有 config 字段);
    4. 记录审计日志(action=risk.profile.apply),含旧值 / 新值 / 预设名。

    应用后用户可再 ``PUT /config/{tenant_id}`` 微调单项参数。
    """
    await set_tenant_id(session, user.tenant_id)
    if user.tenant_id != tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权修改该租户配置")

    if not is_valid_profile(payload.profile_name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"非法预设名: {payload.profile_name},可选: conservative / balanced / aggressive",
        )

    profile_config = get_profile(payload.profile_name)
    if profile_config is None:  # 理论不会走到(已 is_valid_profile 校验),防御性
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"预设 {payload.profile_name} 加载失败",
        )

    # 查找现有配置(租户级 trader_id IS NULL,或指定交易员级)
    if payload.trader_id is None:
        stmt = select(RiskConfig).where(
            RiskConfig.tenant_id == tenant_id, RiskConfig.trader_id.is_(None)
        )
    else:
        stmt = select(RiskConfig).where(
            RiskConfig.tenant_id == tenant_id,
            RiskConfig.trader_id == payload.trader_id,
        )
    result = await session.execute(stmt)
    cfg = result.scalar_one_or_none()

    old_config: dict[str, Any] = {}
    if cfg is None:
        cfg = RiskConfig(
            tenant_id=tenant_id,
            trader_id=payload.trader_id,
            config=profile_config,
            is_active=True,
        )
        session.add(cfg)
    else:
        old_config = dict(cfg.config or {})
        cfg.config = profile_config
        cfg.is_active = True

    await session.flush()
    await _write_audit(
        session,
        tenant_id,
        user.id,
        "risk.profile.apply",
        {
            "profile_name": payload.profile_name,
            "trader_id": str(payload.trader_id) if payload.trader_id else None,
            "old": old_config,
            "new": profile_config,
        },
        resource_id=str(cfg.id),
        request=request,
    )
    await session.refresh(cfg)
    return RiskConfigRead.model_validate(cfg)


__all__ = ["risk_router"]
