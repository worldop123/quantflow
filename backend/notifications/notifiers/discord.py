"""Discord 通知渠道:Webhook URL,Embed 消息。

``address`` 为 Discord webhook URL(https://discord.com/api/webhooks/{id}/{token})。
config 字段(来自 channels_config["discord"],已解密):
    {"enabled": true, "address": "https://discord.com/api/webhooks/..."}

使用 ``httpx`` 异步发送 Embed 消息。Discord 成功返回 HTTP 204 No Content。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)

# Discord Embed 颜色(十进制 RGB):红色 16711680,绿色 65280,蓝色 255
_COLOR_RED = 16711680
_COLOR_GREEN = 65280
_COLOR_BLUE = 255


class DiscordNotifier(Notifier):
    """Discord Webhook 通知渠道(Embed 消息)。"""

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @property
    def name(self) -> str:
        return "discord"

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
        """向 Discord webhook 发送 Embed 消息。"""
        if not address:
            logger.warning("Discord 通知缺少 webhook URL user=%s,跳过", user_id)
            return False

        # 按事件类型选颜色:风控 / 强平 / 幽灵 / 异常 = 红,止盈 = 绿,其余 = 蓝
        red_types = {
            "risk_circuit_break", "margin_call", "liquidation_warning",
            "ghost_position", "exception_recovery", "stop_loss",
        }
        color = _COLOR_RED if event_type in red_types else (
            _COLOR_GREEN if event_type == "take_profit" else _COLOR_BLUE
        )
        # Embed:description 限 4096 字符
        payload = {
            "embeds": [
                {
                    "title": title[:256],
                    "description": text[:4096],
                    "color": color,
                }
            ]
        }
        try:
            resp = await self._http.post(address, json=payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Discord 通知异常 url=%s: %s", address, exc)
            return False
        # Discord 成功返回 204 No Content,部分情况返回 200
        if resp.status_code not in (200, 204):
            logger.warning(
                "Discord 通知失败 status=%s body=%s",
                resp.status_code, resp.text[:200],
            )
            return False
        return True

    async def close(self) -> None:
        await self._http.aclose()


__all__ = ["DiscordNotifier"]
