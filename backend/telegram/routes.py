"""Telegram 机器人路由(对等 feishu/routes.py)。

- ``POST /api/v1/telegram/webhook``:Telegram webhook 回调入口(无鉴权,由 Telegram
  服务器调用;可选校验 ``X-Telegram-Bot-Api-Secret-Token`` 头)。
- ``POST /api/v1/telegram/bind``:用户在系统内主动绑定 Telegram chat_id(需鉴权)。
- ``POST /api/v1/telegram/unbind``:解除绑定(需鉴权)。
- ``POST /api/v1/telegram/poll/start``:启动长轮询模式(无 webhook 时降级,需鉴权)。
- ``POST /api/v1/telegram/poll/stop``:停止长轮询(需鉴权)。
- ``GET /api/v1/telegram/poll/status``:查询长轮询运行状态(需鉴权)。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from common.config import settings
from common.models import Role, User
from saas.dependencies import require_role
from telegram.binding import TelegramBindingManager
from telegram.bot_client import TelegramBotClient
from telegram.webhook import TelegramWebhookHandler

telegram_router = APIRouter()


# ---------------- Webhook 回调 ----------------


@telegram_router.post("/webhook")
async def telegram_webhook(request: Request) -> dict[str, Any]:
    """Telegram webhook 回调入口。

    处理 message / callback_query 等 Update 对象。无鉴权(Telegram 服务器调用);
    若配置了 ``telegram_secret_token``,校验请求头 ``X-Telegram-Bot-Api-Secret-Token``。
    """
    # secret_token 校验(可选,增强安全性,防止伪造回调)
    expected_secret = settings.telegram_secret_token
    if expected_secret:
        provided = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if provided != expected_secret:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid secret token",
            )
    try:
        update = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid json payload"
        ) from exc
    handler = TelegramWebhookHandler.get_instance()
    return await handler.handle_update(update)


# ---------------- 绑定接口 ----------------


class BindRequest(BaseModel):
    """Telegram 绑定请求:chat_id 由用户从 Telegram 获取后提交。

    注:Telegram chat_id 可为负数(群组),用字符串承载。
    """

    chat_id: str = Field(min_length=1, max_length=64)


@telegram_router.post("/bind", status_code=status.HTTP_200_OK)
async def bind_telegram(
    payload: BindRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
) -> dict[str, str]:
    """将当前用户的 Telegram chat_id 绑定到账户。

    需 access token(任意非 viewer 角色)。绑定后该 chat_id 在 Telegram 侧发送指令
    即可代表此用户操作。
    """
    manager = TelegramBindingManager.get_instance()
    try:
        await manager.bind(payload.chat_id, user.tenant_id, user.id)
    except Exception as exc:  # noqa: BLE001
        from common.errors import safe_http_detail  # H14:脱敏
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=safe_http_detail(exc, "绑定失败,请稍后重试", context="telegram.bind"),
        ) from exc
    return {"status": "ok", "chat_id": payload.chat_id}


@telegram_router.post("/unbind", status_code=status.HTTP_200_OK)
async def unbind_telegram(
    payload: BindRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
) -> dict[str, str]:
    """解除 Telegram chat_id 绑定。"""
    manager = TelegramBindingManager.get_instance()
    removed = await manager.unbind(payload.chat_id)
    return {"status": "ok" if removed else "not_found", "chat_id": payload.chat_id}


# ---------------- 长轮询控制 ----------------


@telegram_router.post("/poll/start", status_code=status.HTTP_200_OK)
async def start_poll(
    user: User = Depends(require_role(Role.tenant_admin)),
) -> dict[str, Any]:
    """启动长轮询模式(无 webhook 时降级,需租户管理员鉴权)。

    若已配置 webhook 且未启用 ``telegram_poll_mode``,会先删除 webhook 再启动轮询。
    token 未配置时返回 400。
    """
    bot = TelegramBotClient.get_instance()
    if not bot.available:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Telegram bot token 未配置或已禁用",
        )
    # 切换到长轮询:删除已有 webhook
    await bot.delete_webhook()
    await bot.start_poll_loop()
    return {"status": "ok", "poll_running": bot.poll_running}


@telegram_router.post("/poll/stop", status_code=status.HTTP_200_OK)
async def stop_poll(
    user: User = Depends(require_role(Role.tenant_admin)),
) -> dict[str, Any]:
    """停止长轮询(需租户管理员鉴权)。"""
    bot = TelegramBotClient.get_instance()
    await bot.stop_poll_loop()
    return {"status": "ok", "poll_running": bot.poll_running}


@telegram_router.get("/poll/status", status_code=status.HTTP_200_OK)
async def poll_status(
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
) -> dict[str, Any]:
    """查询长轮询运行状态 + webhook 状态(需鉴权)。"""
    bot = TelegramBotClient.get_instance()
    webhook_info = await bot.get_webhook_info()
    return {
        "available": bot.available,
        "poll_running": bot.poll_running,
        "webhook_url": settings.telegram_webhook_url,
        "webhook_info": webhook_info or {},
    }


__all__ = ["telegram_router"]
