"""Pushbullet 通知渠道:REST API 推送。

``address`` 为 Pushbullet access token(在 Pushbullet 账户设置中创建)。

config 字段(来自 channels_config["pushbullet"],已解密):
    {"enabled": true, "address": "<access_token>"}

使用 ``httpx`` 异步 POST 到 https://api.pushbullet.com/v2/pushes,
请求头携带 ``Access-Token``。Pushbullet 成功返回 HTTP 200。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)

_PUSHBULLET_API_URL = "https://api.pushbullet.com/v2/pushes"


class PushbulletNotifier(Notifier):
    """Pushbullet REST API 通知渠道。"""

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @property
    def name(self) -> str:
        return "pushbullet"

    @property
    def available(self) -> bool:
        # access_token 来自用户偏好(address),非全局配置,故始终视为可用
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
        """向 Pushbullet API 推送 note 消息(access_token 鉴权)。"""
        if not address:
            logger.warning("Pushbullet 通知缺少 access_token user=%s,跳过", user_id)
            return False

        # note 类型推送:title + body,Header 携带 Access-Token
        payload = {
            "type": "note",
            "title": title[:256],
            "body": text[:4096],
        }
        headers = {"Access-Token": address}
        try:
            resp = await self._http.post(_PUSHBULLET_API_URL, json=payload, headers=headers)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Pushbullet 通知异常: %s", exc)
            return False
        if resp.status_code != 200:
            logger.warning(
                "Pushbullet 通知失败 status=%s body=%s",
                resp.status_code, resp.text[:200],
            )
            return False
        return True

    async def close(self) -> None:
        await self._http.aclose()


__all__ = ["PushbulletNotifier"]
