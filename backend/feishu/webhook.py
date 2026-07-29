"""飞书事件订阅回调处理。

处理两类回调:
1. URL 校验(challenge):飞书配置事件订阅时推送 ``url_verification``,原样回 ``challenge``。
2. 消息事件(``im.message.receive_v1``):提取 sender open_id + 文本内容,分发到
   ``CommandRouter.handle``;并将回复通过群 webhook 推送(自建应用消息 API 可用时
   优先回复消息)。

事件加密:若配置了 ``feishu_encrypt_key``,回调 payload 为加密串,需 AES 解密。
当前实现支持明文与 challenge;加密解密在 ``_decrypt_payload`` 中占位(配置缺失时
按明文处理)。

绑定指令:用户发送 "绑定 <access_token>" 时,本处理器校验 JWT 并调
``FeishuBindingManager.bind`` 建立绑定,不进入 CommandRouter。
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from typing import Any

from common.config import settings
from common.security import TOKEN_TYPE_ACCESS, TokenError, decode_token
from feishu.binding import FeishuBindingManager
from feishu.bot_client import FeishuBotClient
from feishu.command_router import CommandRouter

logger = logging.getLogger(__name__)


class FeishuWebhookHandler:
    """飞书事件订阅回调处理器(单例)。"""

    _instance: FeishuWebhookHandler | None = None

    @classmethod
    def get_instance(cls) -> FeishuWebhookHandler:
        """返回全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        self._router = CommandRouter.get_instance()
        self._binding = FeishuBindingManager.get_instance()
        self._bot = FeishuBotClient.get_instance()

    # ---------------- 主入口 ----------------

    async def handle_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        """处理飞书回调事件。

        Returns:
            响应体:URL 校验返回 ``{"challenge": ...}``;消息事件处理完成后返回
            ``{"ok": True}``;无关注事件返回空 dict。
        """
        # 加密负载解密(配置了 encrypt_key 时)
        if "encrypt" in payload:
            payload = self._decrypt_payload(payload["encrypt"])

        # 1) URL 校验
        if payload.get("type") == "url_verification":
            challenge = payload.get("challenge", "")
            logger.info("飞书 URL 校验 challenge=%s", challenge)
            return {"challenge": challenge}

        # 2) verification_token 校验(若配置)
        # H12:原逻辑 `token and token != ...` 在 token 缺失时短路放行(空 token 绕过)。
        # 修复:配置了 verification_token 时,token 必须存在且匹配,否则拒绝。
        token = payload.get("token") or payload.get("header", {}).get("token")
        if settings.feishu_verification_token:
            if not token or token != settings.feishu_verification_token:
                logger.warning("飞书回调 verification_token 缺失或不匹配,拒绝")
                return {"error": "invalid token"}

        # 3) 事件 v2 schema:header.event_type / event
        header = payload.get("header", {})
        event_type = header.get("event_type") or payload.get("event_type")
        event = payload.get("event") or payload

        if event_type == "im.message.receive_v1":
            await self._handle_message_event(event)
            return {"ok": True}

        # 未关注的事件类型,忽略
        logger.debug("飞书回调忽略事件类型: %s", event_type)
        return {}

    # ---------------- 消息事件 ----------------

    async def _handle_message_event(self, event: dict[str, Any]) -> None:
        """处理 im.message.receive_v1 事件:提取文本 → 路由 → 推送回复。"""
        # 提取 sender open_id
        sender = event.get("sender") or {}
        sender_id = sender.get("sender_id") or {}
        open_id = sender_id.get("open_id", "")
        if not open_id:
            logger.warning("飞书消息事件缺少 sender open_id")
            return

        # 提取消息文本
        message = event.get("message") or {}
        msg_type = message.get("message_type", "")
        if msg_type != "text":
            # 非文本消息:提示仅支持文本
            await self._reply(message.get("message_id", ""), "仅支持文本指令。/ Text commands only.")
            return
        content_raw = message.get("content", "{}")
        text = _extract_text(content_raw)
        if not text:
            return

        # 绑定指令优先处理
        if await self._try_bind(open_id, text):
            return

        # 首次自动绑定引导:系统无任何飞书绑定时,首个发消息用户自动绑到 super_admin
        # (一次性引导,免用户手动 "绑定 <token>";已有绑定时此调用为空操作)
        await self._try_autobind(open_id)

        # 路由指令,拿到回复体
        reply_body = await self._router.handle(open_id, text)
        await self._push_reply(open_id, message.get("message_id", ""), reply_body)

    async def _try_autobind(self, open_id: str) -> bool:
        """首次自动绑定:系统零绑定时,将首个 super_admin 绑定到当前 open_id。

        安全策略:
        - 仅当 ``feishu_bindings`` 表为空(零记录)时触发;
        - 绑定 ``created_at`` 最早的 super_admin(主账号);
        - 一旦有任何绑定存在,此方法为空操作,后续新 open_id 必须走 "绑定 <token>" 流程。

        Returns:
            True 表示当前 open_id 已绑定(含本次自动绑定);False 表示未绑定且不满足自动绑定条件。
        """
        # 已绑定则直接返回
        bound = await self._binding.get_tenant(open_id)
        if bound is not None:
            return True
        # 仅零绑定时触发自动绑定
        count = await self._binding.count_bindings()
        if count > 0:
            return False
        admin = await self._binding.find_first_super_admin()
        if admin is None:
            logger.warning("首次自动绑定失败:系统无 super_admin 用户")
            return False
        tenant_id, user_id = admin
        try:
            await self._binding.bind(open_id, tenant_id, user_id)
            logger.info(
                "首次自动绑定成功: open_id=%s → super_admin(user=%s)",
                open_id, user_id,
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.exception("首次自动绑定异常: %s", exc)
            return False

    async def _try_bind(self, open_id: str, text: str) -> bool:
        """处理 "绑定 <access_token>" 指令。

        成功绑定返回 True(不再进入路由);非绑定指令返回 False。
        """
        stripped = text.strip()
        low = stripped.lower()
        if not (low.startswith("绑定") or low.startswith("bind ")):
            return False
        # 提取 token:取首个空白后的部分
        parts = stripped.split(maxsplit=1)
        if len(parts) < 2:
            await self._push_reply(open_id, "", _text_body("请提供 access token:绑定 <token>"))
            return True
        token = parts[1].strip()

        # 2026-07-27(solo-003 S-2):6 位绑定码快捷通道(Web 侧生成,一次性,10min TTL)。
        # 优先于 JWT 解析,避免用户复制整段 access token。
        if token.isdigit() and len(token) == 6:
            from notifications.routes import consume_bind_code

            resolved = await consume_bind_code(token)
            if resolved is None:
                await self._push_reply(open_id, "", _text_body("❌ 绑定码无效或已过期,请在控制台重新生成"))
                return True
            tenant_id, user_id = resolved
            try:
                await self._binding.bind(open_id, tenant_id, user_id)
            except Exception as exc:  # noqa: BLE001
                logger.exception("飞书绑定码绑定失败: %s", exc)
                await self._push_reply(open_id, "", _text_body("❌ 绑定失败,请稍后重试"))
                return True
            await self._push_reply(open_id, "", _text_body("✅ 绑定成功!交易通知将推送到此对话。发送「菜单」开始使用。"))
            return True

        try:
            payload = decode_token(token)
        except TokenError:
            await self._push_reply(open_id, "", _text_body("❌ token 无效或已过期"))
            return True
        if payload.get("type") != TOKEN_TYPE_ACCESS:
            await self._push_reply(open_id, "", _text_body("❌ 请使用 access token 绑定"))
            return True

        import uuid

        user_id_raw = payload.get("sub")
        tenant_id_raw = payload.get("tid")
        if not user_id_raw or not tenant_id_raw:
            await self._push_reply(open_id, "", _text_body("❌ token 缺少必要字段"))
            return True
        try:
            tenant_id = uuid.UUID(str(tenant_id_raw))
            user_id = uuid.UUID(str(user_id_raw))
        except ValueError:
            await self._push_reply(open_id, "", _text_body("❌ token 字段非法"))
            return True

        try:
            await self._binding.bind(open_id, tenant_id, user_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("飞书绑定失败: %s", exc)
            await self._push_reply(open_id, "", _text_body("❌ 绑定失败,请稍后重试"))
            return True
        await self._push_reply(open_id, "", _text_body("✅ 绑定成功!发送「菜单」开始使用。"))
        return True

    # ---------------- 回复推送 ----------------

    async def _push_reply(
        self, open_id: str, message_id: str, reply_body: dict[str, Any]
    ) -> None:
        """推送回复。

        优先级:自建应用凭证可用时,对消息 reply_message(回复原消息);否则通过群
        webhook 推送(reply_body 为文本或卡片体)。两者均不可用则仅记日志。
        """
        if not reply_body:
            return
        # 1) 自建应用可用:优先回复原消息
        if self._bot.app_configured and message_id:
            ok = await self._bot.reply_message(message_id, reply_body)
            if ok:
                return
        # 2) 群 webhook 推送(用户已配置时可用)
        if self._bot.webhook_configured:
            await self._bot.send_via_webhook(reply_body)
            return
        # 3) 均不可用:日志告警,不 mock
        logger.warning("飞书回复通道均不可用(app 凭证 / webhook 缺失),回复已丢弃: %s",
                       str(reply_body)[:200])

    async def _reply(self, message_id: str, text: str) -> None:
        """便捷文本回复。"""
        await self._push_reply("", message_id, _text_body(text))

    # ---------------- 加密解密 ----------------

    def _decrypt_payload(self, encrypt: str) -> dict[str, Any]:
        """解密 AES 加密的事件负载。

        飞书使用 AES-256-CBC,key = SHA256(encrypt_key),iv = load 前 16 字节,
        负载为 base64 编码。``feishu_encrypt_key`` 未配置时回退为按明文 JSON 解析
        (开发期占位,生产须配置 encrypt_key)。
        """
        key_str = settings.feishu_encrypt_key
        if not key_str:
            logger.warning("飞书 encrypt_key 未配置,无法解密加密负载,按明文处理")
            try:
                return json.loads(encrypt)
            except (json.JSONDecodeError, TypeError):
                return {}
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            from cryptography.hazmat.primitives.padding import PKCS7

            key = hashlib.sha256(key_str.encode()).digest()
            data = base64.b64decode(encrypt)
            iv = data[:16]
            cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
            decryptor = cipher.decryptor()
            decrypted = decryptor.update(data[16:]) + decryptor.finalize()
            unpadder = PKCS7(algorithms.AES.block_size).unpadder()
            plain = unpadder.update(decrypted) + unpadder.finalize()
            return json.loads(plain)
        except Exception as exc:  # noqa: BLE001
            logger.exception("飞书事件负载解密失败: %s", exc)
            return {}


# ---------------- 工具 ----------------


def _extract_text(content_raw: str) -> str:
    """从飞书消息 content(JSON 字符串,含 text 字段)提取纯文本。"""
    if not content_raw:
        return ""
    try:
        obj = json.loads(content_raw)
    except (json.JSONDecodeError, TypeError):
        return content_raw
    if isinstance(obj, dict):
        return obj.get("text", "") or ""
    return str(obj)


def _text_body(text: str) -> dict[str, Any]:
    """构造文本消息体。"""
    return {"msg_type": "text", "content": {"text": text}}


def get_webhook_handler() -> FeishuWebhookHandler:
    """返回全局 FeishuWebhookHandler 单例。"""
    return FeishuWebhookHandler.get_instance()


__all__ = ["FeishuWebhookHandler", "get_webhook_handler"]
