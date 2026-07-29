"""套餐模板管理路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。

管理员可创建 / 编辑 / 启停 / 删除套餐模板(PlanTemplate)。
与 ``Plan`` 枚举的关系:``Plan`` 是写死的 3 档(free/pro/enterprise)用于老租户兼容;
``PlanTemplate`` 是可配置的套餐模板表,新增套餐 / 编辑配额 / 启停均通过本组端点。
注册新租户时(auth_service.register_tenant)按 plan_code 查本表创建 Subscription。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.db import get_db
from common.models import Plan, PlanTemplate, Subscription, User

from ._shared import (
    PlanTemplateCreate,
    PlanTemplateListResponse,
    PlanTemplateRead,
    PlanTemplateUpdate,
    _require_confirm,
    _write_admin_audit,
)

router = APIRouter()


def _plan_template_to_read(t: PlanTemplate) -> PlanTemplateRead:
    """PlanTemplate ORM -> PlanTemplateRead。"""
    from decimal import Decimal

    return PlanTemplateRead(
        id=str(t.id),
        code=t.code,
        name=t.name,
        name_en=t.name_en or "",
        description=t.description or "",
        price_monthly=float(t.price_monthly) if isinstance(t.price_monthly, Decimal) else float(t.price_monthly or 0),
        max_traders=int(t.max_traders),
        max_llm_calls_month=int(t.max_llm_calls_month),
        max_position_usd=int(t.max_position_usd),
        features=dict(t.features or {}),
        is_active=bool(t.is_active),
        sort_order=int(t.sort_order),
        created_at=t.created_at.isoformat() if t.created_at else "",
        updated_at=t.updated_at.isoformat() if t.updated_at else "",
    )


@router.get("/plans", response_model=PlanTemplateListResponse)
async def list_plan_templates(
    search: str | None = Query(None, description="搜索 code/name"),
    is_active: bool | None = Query(None, description="按上架状态过滤"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> PlanTemplateListResponse:
    """套餐模板列表(分页 + 搜索 + 上架状态过滤)。

    按 ``sort_order`` 升序、``created_at`` 降序排列。管理员可查看全部套餐
    (含已下架);前端订阅页只展示 ``is_active=True`` 的套餐(由前端过滤)。
    """
    q = select(PlanTemplate)
    if search:
        q = q.where(
            or_(
                PlanTemplate.code.ilike(f"%{search}%"),
                PlanTemplate.name.ilike(f"%{search}%"),
            )
        )
    if is_active is not None:
        q = q.where(PlanTemplate.is_active == is_active)
    # 总数
    count_q = select(func.count()).select_from(q.subquery())
    total = (await session.execute(count_q)).scalar_one()
    # 分页 + 排序
    q = q.order_by(PlanTemplate.sort_order.asc(), PlanTemplate.created_at.desc())
    q = q.offset((page - 1) * page_size).limit(page_size)
    rows = (await session.execute(q)).scalars().all()
    items = [_plan_template_to_read(t) for t in rows]
    return PlanTemplateListResponse(
        items=items, total=int(total), page=page, page_size=page_size
    )


@router.post("/plans", response_model=PlanTemplateRead, status_code=status.HTTP_201_CREATED)
async def create_plan_template(
    payload: PlanTemplateCreate,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> PlanTemplateRead:
    """创建套餐模板。

    - ``code`` 全系统唯一,重复返回 400。
    - 默认 ``is_active=True``(上架),可创建后下架。
    - 创建后立即可被新租户订阅(register_tenant 按 plan_code 查本表)。
    """
    # code 唯一性校验
    existing = (
        await session.execute(
            select(PlanTemplate).where(PlanTemplate.code == payload.code)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"套餐代码 {payload.code} 已存在",
        )
    from decimal import Decimal

    tpl = PlanTemplate(
        code=payload.code,
        name=payload.name,
        name_en=payload.name_en,
        description=payload.description,
        price_monthly=Decimal(str(payload.price_monthly)),
        max_traders=payload.max_traders,
        max_llm_calls_month=payload.max_llm_calls_month,
        max_position_usd=payload.max_position_usd,
        features=payload.features,
        is_active=payload.is_active,
        sort_order=payload.sort_order,
    )
    session.add(tpl)
    await _write_admin_audit(
        session,
        admin,
        action="create_plan_template",
        resource_type="plan_template",
        resource_id=str(tpl.id),
        detail={"code": tpl.code, "name": tpl.name},
    )
    await session.commit()
    await session.refresh(tpl)
    return _plan_template_to_read(tpl)


@router.get("/plans/{plan_id}", response_model=PlanTemplateRead)
async def get_plan_template(
    plan_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> PlanTemplateRead:
    """查询单个套餐模板详情。"""
    tpl = (
        await session.execute(
            select(PlanTemplate).where(PlanTemplate.id == plan_id)
        )
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="套餐模板不存在"
        )
    return _plan_template_to_read(tpl)


@router.put("/plans/{plan_id}", response_model=PlanTemplateRead)
async def update_plan_template(
    plan_id: uuid.UUID,
    payload: PlanTemplateUpdate,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> PlanTemplateRead:
    """更新套餐模板(部分更新,未传字段保留原值)。

    可更新 name/description/price/配额/features/is_active/sort_order。
    ``code`` 不可改(避免破坏已订阅租户的 plan_code 引用)。
    """
    tpl = (
        await session.execute(
            select(PlanTemplate).where(PlanTemplate.id == plan_id)
        )
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="套餐模板不存在"
        )
    from decimal import Decimal

    changes: dict[str, Any] = {}
    if payload.name is not None:
        tpl.name = payload.name
        changes["name"] = payload.name
    if payload.name_en is not None:
        tpl.name_en = payload.name_en
        changes["name_en"] = payload.name_en
    if payload.description is not None:
        tpl.description = payload.description
        changes["description"] = payload.description
    if payload.price_monthly is not None:
        tpl.price_monthly = Decimal(str(payload.price_monthly))
        changes["price_monthly"] = payload.price_monthly
    if payload.max_traders is not None:
        tpl.max_traders = payload.max_traders
        changes["max_traders"] = payload.max_traders
    if payload.max_llm_calls_month is not None:
        tpl.max_llm_calls_month = payload.max_llm_calls_month
        changes["max_llm_calls_month"] = payload.max_llm_calls_month
    if payload.max_position_usd is not None:
        tpl.max_position_usd = payload.max_position_usd
        changes["max_position_usd"] = payload.max_position_usd
    if payload.features is not None:
        tpl.features = payload.features
        changes["features"] = payload.features
    if payload.is_active is not None:
        tpl.is_active = payload.is_active
        changes["is_active"] = payload.is_active
    if payload.sort_order is not None:
        tpl.sort_order = payload.sort_order
        changes["sort_order"] = payload.sort_order
    await _write_admin_audit(
        session,
        admin,
        action="update_plan_template",
        resource_type="plan_template",
        resource_id=str(tpl.id),
        detail={"code": tpl.code, "changes": changes},
    )
    await session.commit()
    await session.refresh(tpl)
    return _plan_template_to_read(tpl)


@router.post("/plans/{plan_id}/disable", response_model=PlanTemplateRead)
async def disable_plan_template(
    plan_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> PlanTemplateRead:
    """下架套餐模板(下架后不可新订阅,已订阅租户不受影响)。"""
    tpl = (
        await session.execute(
            select(PlanTemplate).where(PlanTemplate.id == plan_id)
        )
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="套餐模板不存在"
        )
    tpl.is_active = False
    await _write_admin_audit(
        session,
        admin,
        action="disable_plan_template",
        resource_type="plan_template",
        resource_id=str(tpl.id),
        detail={"code": tpl.code},
    )
    await session.commit()
    await session.refresh(tpl)
    return _plan_template_to_read(tpl)


@router.post("/plans/{plan_id}/enable", response_model=PlanTemplateRead)
async def enable_plan_template(
    plan_id: uuid.UUID,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> PlanTemplateRead:
    """上架套餐模板(上架后可被新租户订阅)。"""
    tpl = (
        await session.execute(
            select(PlanTemplate).where(PlanTemplate.id == plan_id)
        )
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="套餐模板不存在"
        )
    tpl.is_active = True
    await _write_admin_audit(
        session,
        admin,
        action="enable_plan_template",
        resource_type="plan_template",
        resource_id=str(tpl.id),
        detail={"code": tpl.code},
    )
    await session.commit()
    await session.refresh(tpl)
    return _plan_template_to_read(tpl)


@router.delete("/plans/{plan_id}", response_model=dict)
async def delete_plan_template(
    plan_id: uuid.UUID,
    confirm: bool = Query(False, description="二次确认,必须传 true"),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """删除套餐模板(危险操作,需 confirm=true)。

    防御:若仍有租户订阅此套餐(``Subscription.plan_code == tpl.code`` 或老租户
    ``Subscription.plan == Plan(tpl.code)``),拒绝删除,需先迁移租户到其他套餐。
    ``Plan`` 枚举的 3 个固定值(free/pro/enterprise)不可删除(seed 模板)。
    """
    _require_confirm(confirm, "删除套餐模板")
    tpl = (
        await session.execute(
            select(PlanTemplate).where(PlanTemplate.id == plan_id)
        )
    ).scalar_one_or_none()
    if tpl is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="套餐模板不存在"
        )
    # 防御:仍有租户订阅时拒绝删除
    # - 新租户:Subscription.plan_code == tpl.code(2026-07-25 新增列)
    # - 老租户:Subscription.plan_code IS NULL 且 Subscription.plan == Plan(tpl.code)
    #   (仅当 tpl.code 属于 Plan 枚举时才查,否则跳过避免 ValueError)
    or_clauses = [Subscription.plan_code == tpl.code]
    try:
        plan_enum = Plan(tpl.code)
        or_clauses.append(
            (Subscription.plan_code.is_(None)) & (Subscription.plan == plan_enum)
        )
    except ValueError:
        pass  # tpl.code 不在 Plan 枚举中,只查 plan_code 列即可
    sub_count = (
        await session.execute(
            select(func.count())
            .select_from(Subscription.__table__)
            .where(or_(*or_clauses))
        )
    ).scalar_one()
    if sub_count and int(sub_count) > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"仍有 {sub_count} 个租户订阅此套餐,请先迁移租户到其他套餐后再删除",
        )
    code = tpl.code
    await session.delete(tpl)
    await _write_admin_audit(
        session,
        admin,
        action="delete_plan_template",
        resource_type="plan_template",
        resource_id=str(plan_id),
        detail={"code": code},
    )
    await session.commit()
    return {"status": "deleted", "code": code}
