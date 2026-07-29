"""邮件渠道:SMTP 发送。

SMTP 配置(smtp_host / smtp_username / smtp_password)缺失时 ``available=False``,
``send`` 跳过并日志告警,不 mock。使用标准库 ``smtplib`` 经 ``asyncio.to_thread``
异步发送,避免引入额外依赖。SSL 直连(smtp_use_ssl=true)用 ``SMTP_SSL``,
否则用 ``SMTP`` + ``starttls``。
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
import uuid
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from common.config import settings
from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)


class EmailNotifier(Notifier):
    """SMTP 邮件通知渠道。"""

    @property
    def name(self) -> str:
        return "email"

    @property
    def available(self) -> bool:
        return bool(settings.smtp_host and settings.smtp_username)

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
        """向 address(邮箱)发送 HTML + 纯文本邮件。"""
        if not self.available:
            logger.warning("SMTP 未配置,跳过邮件通知(不 mock)")
            return False
        if not address:
            logger.warning("邮件通知缺少收件地址 user=%s", user_id)
            return False
        # F-4(solo-019):OAuth 占位邮箱(@oauth.local)不可收信,SMTP 会硬退信。
        # 防御性过滤:即使上游(event_bus / auth_verify_service 等)未拦截,这里也兜底跳过。
        if address.lower().endswith("@oauth.local"):
            logger.warning(
                "跳过 OAuth 占位邮箱发送 user=%s address=%s (不可收信,会硬退信)",
                user_id, address,
            )
            return False

        # 构造邮件(纯文本 + 简单 HTML 包裹)
        msg = MIMEMultipart("alternative")
        msg["Subject"] = title
        msg["From"] = f"{settings.smtp_from_name} <{settings.smtp_username}>"
        msg["To"] = address
        msg.attach(MIMEText(text, "plain", "utf-8"))
        # HTML:保留换行,等宽字体提升可读性
        html_body = (
            f"<div style='font-family:monospace;white-space:pre-wrap;'>"
            f"{text}</div>"
        )
        msg.attach(MIMEText(html_body, "html", "utf-8"))

        try:
            # 在线程池中执行阻塞的 SMTP 调用,不阻塞事件循环
            await asyncio.to_thread(self._smtp_send, msg, address)
        except Exception as exc:  # noqa: BLE001
            logger.warning("邮件发送失败 to=%s: %s", address, exc)
            return False
        return True

    def _smtp_send(self, msg: MIMEMultipart, to_addr: str) -> None:
        """同步 SMTP 发送(在线程池中执行)。"""
        ctx = ssl.create_default_context()
        if settings.smtp_use_ssl:
            with smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, context=ctx, timeout=15
            ) as server:
                server.login(settings.smtp_username, settings.smtp_password)
                server.sendmail(settings.smtp_username, [to_addr], msg.as_string())
        else:
            with smtplib.SMTP(
                settings.smtp_host, settings.smtp_port, timeout=15
            ) as server:
                server.ehlo()
                server.starttls(context=ctx)
                server.ehlo()
                server.login(settings.smtp_username, settings.smtp_password)
                server.sendmail(settings.smtp_username, [to_addr], msg.as_string())


__all__ = ["EmailNotifier"]
