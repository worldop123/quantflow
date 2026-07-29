"""Slack 通知渠道:Webhook URL,Block Kit 消息。

``address`` 为 Slack Incoming Webhook URL(https://hooks.slack.com/services/...)。
config 字段(来自 channels_config["slack"],已解密):
    {"enabled": true, "address": "https://hooks.slack.com/services/T.../B.../..."}

使用 ``httpx`` 异步发送 Block Kit 消息(header + section)。
Slack 成功返回 HTTP 200 + 正文 "ok"。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)


class SlackNotifier(Notifier):
    """Slack Webhook 通知渠道(Block Kit 消息)。"""

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @property
    def name(self) -> str:
        return "slack"

    @property
    def available(self) -> bool:
        # webhook URL 来自用户偏好(address),非全局配置,故始终视为可用
        return True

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
        """向 Slack webhook 发送 Block Kit 消息(header + section)。"""
        if not address:
            logger.warning("Slack 通知缺少 webhook URL user=%s,跳过", user_id)
            return False

        # Block Kit:header block(标题)+ section block(mrkdwn 正文)
        payload = {
            "blocks": [
                {
                    "type": "header",
                    "text": {"type": "plain_text", "text": title[:150]},
                },
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": text[:3000]},
                },
            ]
        }
        try:
            resp = await self._http.post(address, json=payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Slack 通知异常 url=%s: %s", address, exc)
            return False
        # Slack 成功返回 200 + 正文 "ok"
        if resp.status_code != 200 or resp.text.strip() != "ok":
            logger.warning(
                "Slack 通知失败 status=%s body=%s",
                resp.status_code, resp.text[:200],
            )
            return False
        return True

    async def close(self) -> None:
        await self._http.aclose()


__all__ = ["SlackNotifier"]
