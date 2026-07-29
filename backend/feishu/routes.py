"""飞书机器人路由。

- ``POST /api/v1/feishu/webhook``:飞书事件订阅回调入口(无需鉴权,由飞书服务器调用)。
- ``POST /api/v1/feishu/bind``:用户在系统内主动绑定飞书 open_id(需 access token)。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from common.models import Role, User
from feishu.binding import FeishuBindingManager
from feishu.webhook import FeishuWebhookHandler
from saas.dependencies import require_role

feishu_router = APIRouter()


# ---------------- Webhook 回调 ----------------


@feishu_router.post("/webhook")
async def feishu_webhook(request: Request) -> dict[str, Any]:
    """飞书事件订阅回调入口。

    处理 URL 校验(challenge)与消息事件(``im.message.receive_v1``)。
    无需鉴权(飞书服务器调用);``verification_token`` 在 handler 内校验。
    """
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid json payload"
        ) from exc
    handler = FeishuWebhookHandler.get_instance()
    return await handler.handle_event(payload)


# ---------------- 绑定接口 ----------------


class BindRequest(BaseModel):
    """飞书绑定请求:open_id 由用户从飞书获取后提交。"""

    open_id: str = Field(min_length=1, max_length=128)


@feishu_router.post("/bind", status_code=status.HTTP_200_OK)
async def bind_feishu(
    payload: BindRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
) -> dict[str, str]:
    """将当前用户的飞书 open_id 绑定到账户。

    需 access token(任意非 viewer 角色)。绑定后该 open_id 在飞书侧发送指令
    即可代表此用户操作。
    """
    manager = FeishuBindingManager.get_instance()
    try:
        await manager.bind(payload.open_id, user.tenant_id, user.id)
    except Exception as exc:  # noqa: BLE001
        from common.errors import safe_http_detail  # H14:脱敏
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_http_detail(exc, "绑定失败,请稍后重试", context="feishu.bind"),
        ) from exc
    return {"status": "ok", "open_id": payload.open_id}


@feishu_router.post("/unbind", status_code=status.HTTP_200_OK)
async def unbind_feishu(
    payload: BindRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
) -> dict[str, str]:
    """解除飞书 open_id 绑定。"""
    manager = FeishuBindingManager.get_instance()
    removed = await manager.unbind(payload.open_id)
    return {"status": "ok" if removed else "not_found", "open_id": payload.open_id}


__all__ = ["feishu_router"]
