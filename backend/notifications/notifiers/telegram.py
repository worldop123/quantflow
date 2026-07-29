"""Telegram 通知渠道:Bot API 发送消息。

``telegram_bot_token`` 缺失时 ``available=False``,``send`` 跳过并日志告警。
``address`` 为目标 chat_id(用户/群);为空时回退到全局 ``telegram_chat_id`` 配置。
使用 ``httpx`` 异步调用 Telegram Bot API 的 ``sendMessage``。

2026-07-26 修复:Telegram 严格 Markdown 解析器对未转义的特殊字符(``_ * [ ]` ` ``)
报 400 "can't parse entities",导致含 ``_`` 的消息(如 trader_name、symbol、reason
含下划线)全部投递失败。现:
1. 标题加粗用 ``*...*``(标题受控,安全);
2. 正文先转义 Markdown 特殊字符,再重新插入受控的加粗标记;
3. 若 Markdown 仍 400,自动回退纯文本重发一次(确保消息必达)。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx

from common.config import settings
from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)

# Telegram Bot API 基础域名
_TELEGRAM_API_BASE = "https://api.telegram.org"

# Telegram legacy Markdown 需转义的特殊字符(在正文非加粗区域)
# 参考: https://core.telegram.org/bots/api#markdown-style
_MD_ESCAPE_CHARS = r"_*[]`"


def _escape_md(text: str) -> str:
    """转义 Telegram Markdown 特殊字符(用于正文非格式区域)。

    将 ``_`` ``*`` ``[`` ``]`` `` ` `` 前加反斜杠,避免被解析为格式标记。
    标题另行用 ``*...*`` 包裹加粗(标题内容也应转义,但标题一般受控)。
    """
    out = []
    for ch in str(text):
        if ch in _MD_ESCAPE_CHARS:
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


class TelegramNotifier(Notifier):
    """Telegram Bot 通知渠道。"""

    def __init__(self) -> None:
        # 共享 httpx 异步客户端(连接池复用)
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @property
    def name(self) -> str:
        return "telegram"

    @property
    def available(self) -> bool:
        return bool(settings.telegram_bot_token)

    async def _post(self, url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """发送一次请求,返回 (status_code, json_body)。网络异常返回 (0, {})。"""
        try:
            resp = await self._http.post(url, json=payload)
            try:
                data = resp.json()
            except Exception:  # noqa: BLE001
                data = {"_raw": resp.text[:200]}
            return resp.status_code, data
        except Exception as exc:  # noqa: BLE001
            logger.warning("Telegram 通知网络异常 chat_id=%s: %s", payload.get("chat_id"), exc)
            return 0, {}

    async def send(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        lang: str,
        event_type: str,
        title: str,
        text: str,
        card: dict[str, Any],
        address: str,
        config: dict[str, Any] | None = None,
    ) -> bool:
        """通过 Telegram Bot API 发送消息。

        优先用 Markdown(标题加粗 + 正文转义);若 Telegram 仍报 400 解析错误,
        自动回退纯文本重发一次,确保通知必达(宁可丢格式也不丢消息)。
        """
        if not self.available:
            logger.warning("Telegram bot_token 未配置,跳过通知(不 mock)")
            return False
        # chat_id 优先用偏好地址,为空回退全局配置
        chat_id = address or settings.telegram_chat_id
        if not chat_id:
            logger.warning("Telegram 通知缺少 chat_id user=%s", user_id)
            return False

        url = f"{_TELEGRAM_API_BASE}/bot{settings.telegram_bot_token}/sendMessage"

        # ---- 第一次尝试:Markdown(标题加粗,正文转义)----
        # 标题受控(模板生成),用 *...* 包裹加粗;正文转义特殊字符
        safe_title = _escape_md(title)
        safe_text = _escape_md(text)
        md_text = f"*{safe_title}*\n\n{safe_text}"
        status, data = await self._post(url, {
            "chat_id": chat_id,
            "text": md_text,
            "parse_mode": "Markdown",
        })
        if status == 200 and data.get("ok"):
            return True

        # ---- 400 解析错误:回退纯文本(去掉所有 Markdown 标记)----
        if status == 400 or (data and "can't parse entities" in str(data.get("description", ""))):
            logger.info(
                "Telegram Markdown 解析失败,回退纯文本 chat_id=%s event=%s desc=%s",
                chat_id, event_type, str(data.get("description", ""))[:80],
            )
            # 纯文本:标题用 「」 包裹,正文原样(不转义,不用 parse_mode)
            plain_text = f"「{title}」\n\n{text}"
            status2, data2 = await self._post(url, {
                "chat_id": chat_id,
                "text": plain_text,
                # 不设 parse_mode = 纯文本
            })
            if status2 == 200 and data2.get("ok"):
                return True
            logger.warning(
                "Telegram 纯文本回退仍失败 chat_id=%s status=%s body=%s",
                chat_id, status2, data2,
            )
            return False

        # 其他错误(401 token 失效 / 429 限流 / 网络等)
        logger.warning(
            "Telegram 通知失败 chat_id=%s status=%s body=%s",
            chat_id, status, data,
        )
        return False

    async def close(self) -> None:
        await self._http.aclose()


__all__ = ["TelegramNotifier"]
