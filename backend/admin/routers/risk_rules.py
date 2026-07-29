"""风控规则管理路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。

注意:``_default_risk_rules()`` 默认值生成函数已上移至 ``_shared.py``,
因为 ``_ensure_configs_loaded``(共享层)需调用它惰性初始化 ``_risk_rules`` 全局。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.db import get_db
from common.models import User

from ._shared import (
    RiskRuleUpdatePayload,
    _ensure_configs_loaded,
    _risk_rules,
    _schedule_config_save,
    _write_admin_audit,
)

router = APIRouter()


@router.get("/risk/rules")
async def list_risk_rules(
    admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """全局风控规则列表。"""
    _ensure_configs_loaded()
    return {"items": _risk_rules, "total": len(_risk_rules)}


@router.put("/risk/rules/{rule_id}")
async def update_risk_rule(
    rule_id: str,
    payload: RiskRuleUpdatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """编辑全局风控规则。"""
    _ensure_configs_loaded()
    target = next((r for r in _risk_rules if r["id"] == rule_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="风控规则不存在")

    before = dict(target)  # Phase 4.5:变更前快照
    changes: dict[str, Any] = {}
    if payload.label is not None:
        target["label"] = payload.label
        changes["label"] = payload.label
    if payload.description is not None:
        target["description"] = payload.description
        changes["description"] = payload.description
    if payload.value is not None:
        target["value"] = payload.value
        changes["value"] = payload.value
    if payload.unit is not None:
        target["unit"] = payload.unit
        changes["unit"] = payload.unit
    if payload.is_active is not None:
        target["is_active"] = payload.is_active
        changes["is_active"] = payload.is_active

    _schedule_config_save({"risk_rules"})
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="risk_rule.update",
        resource_type="risk_rule",
        resource_id=rule_id,
        detail=changes,
        before=before,
        after=dict(target),  # Phase 4.5:变更后快照
        request=request,
    )
    await session.commit()
    return target
