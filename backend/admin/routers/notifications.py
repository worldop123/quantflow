"""通知模板管理路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。

solo-003 S-2(2026-07-27):新增「通知绑定总览」端点 — admin 可查看所有用户的
官方机器人绑定状态(feishu open_id / telegram chat_id 等),并可手动测试发送,
验证用户绑定是否生效。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.db import get_db
from common.models import NotificationPreference, User
from notifications.preferences import _decrypt_all, mask_channel_config
from notifications.templates import TEMPLATES

from ._shared import (
    NotificationTemplateItem,
    NotificationTemplateUpdatePayload,
    _schedule_config_save,
    _template_overrides,
    _write_admin_audit,
)

router = APIRouter()


@router.get("/notifications/templates")
async def list_notification_templates(
    admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """通知模板列表(从 TEMPLATES 派生 + 内存覆盖)。"""
    items: list[NotificationTemplateItem] = []
    for event_key, langs in TEMPLATES.items():
        override = _template_overrides.get(event_key, {})
        zh = {**langs.get("zh", {}), **override.get("zh", {})}
        en = {**langs.get("en", {}), **override.get("en", {})}
        items.append(
            NotificationTemplateItem(
                id=event_key,
                event_type=event_key,
                title_zh=zh.get("title", ""),
                body_zh=zh.get("body", ""),
                title_en=en.get("title", ""),
                body_en=en.get("body", ""),
            )
        )
    return {"items": items, "total": len(items)}


@router.put("/notifications/templates/{template_id}")
async def update_notification_template(
    template_id: str,
    payload: NotificationTemplateUpdatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> NotificationTemplateItem:
    """编辑通知模板(覆盖内存中的 zh/en 标题与正文)。"""
    if template_id not in TEMPLATES:
        raise HTTPException(status_code=404, detail="通知模板不存在")

    override = _template_overrides.setdefault(template_id, {"zh": {}, "en": {}})
    before = {"zh": dict(override["zh"]), "en": dict(override["en"])}  # Phase 4.5:变更前快照
    if payload.title_zh is not None:
        override["zh"]["title"] = payload.title_zh
    if payload.body_zh is not None:
        override["zh"]["body"] = payload.body_zh
    if payload.title_en is not None:
        override["en"]["title"] = payload.title_en
    if payload.body_en is not None:
        override["en"]["body"] = payload.body_en
    after = {"zh": dict(override["zh"]), "en": dict(override["en"])}  # Phase 4.5:变更后快照

    _schedule_config_save({"template_overrides"})
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="notification_template.update",
        resource_type="notification_template",
        resource_id=template_id,
        detail=payload.model_dump(exclude_none=True),
        before=before,
        after=after,
        request=request,
    )
    await session.commit()

    base = TEMPLATES[template_id]
    zh = {**base.get("zh", {}), **override["zh"]}
    en = {**base.get("en", {}), **override["en"]}
    return NotificationTemplateItem(
        id=template_id,
        event_type=template_id,
        title_zh=zh.get("title", ""),
        body_zh=zh.get("body", ""),
        title_en=en.get("title", ""),
        body_en=en.get("body", ""),
    )


# ---------------- solo-003 S-2:通知绑定总览 ----------------
#
# 用户原话:"飞书或者telegram让用户填写自己相关的群聊或者把官方我创建的机器人
# 拉进去就可以获取自己账号的通知了绑定自己的账号id或者通知那些"
#
# admin 可查看全租户用户的通知绑定状态:邮箱 / 飞书 open_id / Telegram chat_id /
# 其他渠道地址(脱敏),并可手动触发测试发送验证某用户绑定是否生效。
#
# 与 KeyStore(notifier 类,scope=SYSTEM_DEFAULT)配套:管理员在 KeyStore 配官方
# 机器人 Token,在本端点查看用户绑定 chat_id 的状态,二者齐备即可正常推送。


class NotificationBindingItem(BaseModel):
    """单用户通知绑定视图(脱敏)。"""

    model_config = ConfigDict(from_attributes=True)

    user_id: uuid.UUID
    email: str
    role: str
    is_active: bool
    language: str
    channels_config_masked: dict[str, Any]
    event_types: dict[str, bool]
    bound_channels: list[str] = []  # 已绑定地址的渠道清单(便于前端表格展示)


class NotificationBindingList(BaseModel):
    """通知绑定总览列表响应。"""

    items: list[NotificationBindingItem]
    total: int
    page: int
    page_size: int


@router.get("/notifications/bindings", response_model=NotificationBindingList)
async def list_notification_bindings(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    search: str | None = Query(default=None, description="按 email 模糊搜索"),
    bound_only: bool = Query(
        default=False, description="仅展示已绑定至少一个渠道地址的用户"
    ),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> NotificationBindingList:
    """列出所有用户的通知绑定状态(脱敏)。

    solo-003 S-2:admin 在后台查看哪些用户已绑定飞书 / Telegram / 邮箱,
    哪些还未绑定(便于引导用户完成绑定)。

    返回字段:
    - channels_config_masked: 所有渠道配置(敏感字段脱敏,如 "ab***yz")
    - bound_channels: 已绑定地址的渠道清单(如 ["feishu","telegram"])
    - event_types: 事件类别订阅矩阵

    支持 ?bound_only=true 仅查已绑定用户;?search=email 模糊搜索。
    """
    base = select(User, NotificationPreference).outerjoin(
        NotificationPreference, NotificationPreference.user_id == User.id
    )
    if search:
        base = base.where(User.email.ilike(f"%{search}%"))
    base = base.order_by(User.created_at.desc())

    # 先查 total
    count_stmt = select(User)
    if search:
        count_stmt = count_stmt.where(User.email.ilike(f"%{search}%"))
    total_result = await session.execute(count_stmt)
    total = len(total_result.scalars().all())

    # 分页查询
    stmt = base.limit(page_size).offset((page - 1) * page_size)
    result = await session.execute(stmt)
    rows = result.all()

    items: list[NotificationBindingItem] = []
    for user, pref in rows:
        if pref is None or not pref.channels_config:
            channels_cfg_decrypted: dict[str, Any] = {}
            channels_masked: dict[str, Any] = {}
            event_types: dict[str, bool] = pref.event_types if pref else {}
        else:
            channels_cfg_decrypted = _decrypt_all(dict(pref.channels_config))
            channels_masked = mask_channel_config(channels_cfg_decrypted)
            event_types = pref.event_types or {}

        # 计算 bound_channels:有 address 的渠道
        bound_channels = [
            ch
            for ch, cfg in channels_cfg_decrypted.items()
            if isinstance(cfg, dict) and cfg.get("address")
        ]

        if bound_only and not bound_channels:
            continue

        items.append(
            NotificationBindingItem(
                user_id=user.id,
                email=user.email,
                role=user.role,
                is_active=user.is_active,
                language=user.language or "zh",
                channels_config_masked=channels_masked,
                event_types=event_types,
                bound_channels=bound_channels,
            )
        )

    return NotificationBindingList(
        items=items,
        total=len(items),
        page=page,
        page_size=page_size,
    )


class AdminTestSendPayload(BaseModel):
    """admin 手动测试某用户绑定的请求。"""

    channel: str | None = None  # None = 测试该用户所有已启用渠道
