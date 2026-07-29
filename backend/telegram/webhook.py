"""Telegram Update 对象回调处理(对等 feishu/webhook.py)。

处理两类 Update:
1. ``message``:用户文本消息。提取 chat_id + text → 绑定指令优先 → 路由 → 推送回复。
2. ``callback_query``:InlineKeyboard 按钮回调。应答 callback_query 并按 callback_data
   分发到会话状态机(``sess:`` 前缀)或菜单类按钮。

绑定指令:用户发送 "绑定 <access_token>" / "bind <access_token>" 时,本处理器校验
JWT 并调 ``TelegramBindingManager.bind`` 建立绑定,不进入 CommandRouter。

回复推送:通过 ``TelegramBotClient.send_message`` / ``send_inline_keyboard`` 推送
Markdown 文本;token 未配置时丢弃并日志告警(不 mock)。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from common.security import TOKEN_TYPE_ACCESS, TokenError, decode_token
from telegram.binding import TelegramBindingManager
from telegram.bot_client import TelegramBotClient
from telegram.command_router import TelegramCommandRouter
from telegram.session import TelegramSessionManager

logger = logging.getLogger(__name__)


class TelegramWebhookHandler:
    """Telegram Update 回调处理器(单例)。"""

    _instance: TelegramWebhookHandler | None = None

    @classmethod
    def get_instance(cls) -> TelegramWebhookHandler:
        """返回全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        self._router = TelegramCommandRouter.get_instance()
        self._binding = TelegramBindingManager.get_instance()
        self._bot = TelegramBotClient.get_instance()
        self._session = TelegramSessionManager.get_instance()

    # ---------------- 主入口 ----------------

    async def handle_update(self, update: dict[str, Any]) -> dict[str, Any]:
        """处理单个 Telegram Update 对象。

        Returns:
            ``{"ok": True}`` 表示已处理;无关注事件返回空 dict。
            (Telegram webhook 要求 200 响应,内容不限)
        """
        if not isinstance(update, dict):
            return {}

        # 优先处理 callback_query(InlineKeyboard 按钮点击)
        if "callback_query" in update:
            await self._handle_callback_query(update["callback_query"])
            return {"ok": True}

        # 处理 message(文本 / 命令)
        if "message" in update:
            await self._handle_message(update["message"])
            return {"ok": True}

        # 未关注的 update 类型(channel_post / edited_message 等),忽略
        logger.debug("Telegram 忽略 update 类型: %s", list(update.keys()))
        return {}

    # ---------------- 消息事件 ----------------

    async def _handle_message(self, message: dict[str, Any]) -> None:
        """处理 message:提取 chat_id + text → 绑定优先 → 路由 → 推送回复。"""
        chat = message.get("chat") or {}
        chat_id_raw = chat.get("id")
        if chat_id_raw is None:
            logger.warning("Telegram 消息缺少 chat.id")
            return
        chat_id = str(chat_id_raw)

        # 仅处理文本消息
        if "text" not in message:
            await self._push_reply(chat_id, {"text": "仅支持文本指令。/ Text commands only."})
            return
        text = message.get("text", "") or ""
        if not text.strip():
            return

        # 绑定指令优先处理
        if await self._try_bind(chat_id, text):
            return

        # 路由指令,拿到回复体
        reply = await self._router.handle(chat_id, text)
        await self._push_reply(chat_id, reply)

    # ---------------- 回调查询(InlineKeyboard)----------------

    async def _handle_callback_query(self, callback_query: dict[str, Any]) -> None:
        """处理 InlineKeyboard 按钮回调。

        callback_data 编码:
        - ``sess:<step>:<value>``:会话状态机内的点选(如交易所选择)。
        - ``menu:<cmd>``:菜单类按钮(如 menu:positions),转换为对应指令文本路由。
        """
        cq_id = callback_query.get("id", "")
        data = callback_query.get("data", "") or ""
        message = callback_query.get("message") or {}
        chat = message.get("chat") or {}
        chat_id_raw = chat.get("id")
        if chat_id_raw is None:
            # 仍需应答以消除 loading
            await self._bot.answer_callback_query(cq_id)
            return
        chat_id = str(chat_id_raw)

        # 会话类回调(sess: 前缀)
        if data.startswith("sess:"):
            bound = await self._binding.get_tenant(chat_id)
            if bound is None:
                await self._bot.answer_callback_query(cq_id, "未绑定账号")
                await self._push_reply(chat_id, {"text": "⚠️ 未绑定账号,请先发送「绑定 <access_token>」。"})
                return
            tenant_id, user_id = bound
            session_reply = await self._session.handle_callback(
                chat_id, tenant_id, user_id, data
            )
            await self._bot.answer_callback_query(cq_id)
            if session_reply:
                await self._push_reply(chat_id, session_reply)
            return

        # 菜单类回调(menu: 前缀)→ 转为指令文本走路由
        if data.startswith("menu:"):
            cmd = data.split(":", 1)[1] if ":" in data else ""
            await self._bot.answer_callback_query(cq_id)
            if cmd:
                reply = await self._router.handle(chat_id, cmd)
                await self._push_reply(chat_id, reply)
            return

        # 未知 callback_data,仅应答
        await self._bot.answer_callback_query(cq_id)

    # ---------------- 绑定 ----------------

    async def _try_bind(self, chat_id: str, text: str) -> bool:
        """处理 "绑定 <access_token>" / "bind <access_token>" 指令。

        成功绑定返回 True(不再进入路由);非绑定指令返回 False。
        """
        stripped = text.strip()
        low = stripped.lower()
        # 兼容 /bind <token> 斜杠命令
        if not (low.startswith("绑定") or low.startswith("bind ") or low.startswith("/bind ")):
            return False
        # 提取 token:取首个空白后的部分
        parts = stripped.split(maxsplit=1)
        if len(parts) < 2:
            await self._push_reply(chat_id, {"text": "请提供 access token:绑定 <token>"})
            return True
        token = parts[1].strip()

        # 2026-07-27(solo-003 S-2):6 位绑定码快捷通道(对等 feishu/webhook.py)。
        if token.isdigit() and len(token) == 6:
            from notifications.routes import consume_bind_code

            resolved = await consume_bind_code(token)
            if resolved is None:
                await self._push_reply(chat_id, {"text": "❌ 绑定码无效或已过期,请在控制台重新生成"})
                return True
            tenant_id, user_id = resolved
            try:
                await self._binding.bind(chat_id, tenant_id, user_id)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Telegram 绑定码绑定失败: %s", exc)
                await self._push_reply(chat_id, {"text": "❌ 绑定失败,请稍后重试"})
                return True
            await self._push_reply(chat_id, {"text": "✅ 绑定成功!交易通知将推送到此对话。发送「菜单」开始使用。"})
            return True

        try:
            payload = decode_token(token)
        except TokenError:
            await self._push_reply(chat_id, {"text": "❌ token 无效或已过期"})
            return True
        if payload.get("type") != TOKEN_TYPE_ACCESS:
            await self._push_reply(chat_id, {"text": "❌ 请使用 access token 绑定"})
            return True

        user_id_raw = payload.get("sub")
        tenant_id_raw = payload.get("tid")
        if not user_id_raw or not tenant_id_raw:
            await self._push_reply(chat_id, {"text": "❌ token 缺少必要字段"})
            return True
        try:
            tenant_id = uuid.UUID(str(tenant_id_raw))
            user_id = uuid.UUID(str(user_id_raw))
        except ValueError:
            await self._push_reply(chat_id, {"text": "❌ token 字段非法"})
            return True

        try:
            await self._binding.bind(chat_id, tenant_id, user_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Telegram 绑定失败: %s", exc)
            await self._push_reply(chat_id, {"text": "❌ 绑定失败,请稍后重试"})
            return True
        await self._push_reply(chat_id, {"text": "✅ 绑定成功!发送「菜单」开始使用。"})
        return True

    # ---------------- 回复推送 ----------------

    async def _push_reply(self, chat_id: str, reply: dict[str, Any]) -> None:
        """推送回复到 Telegram。

        reply 字段:text(Markdown 文本)、inline_keyboard(可选二维按钮列表)。
        token 未配置时丢弃并日志告警(不 mock)。
        """
        if not reply:
            return
        text = reply.get("text", "")
        inline_keyboard = reply.get("inline_keyboard")
        if inline_keyboard:
            await self._bot.send_inline_keyboard(chat_id, text, inline_keyboard)
        else:
            await self._bot.send_message(chat_id, text)


def get_webhook_handler() -> TelegramWebhookHandler:
    """返回全局 TelegramWebhookHandler 单例。"""
    return TelegramWebhookHandler.get_instance()


__all__ = ["TelegramWebhookHandler", "get_webhook_handler"]
