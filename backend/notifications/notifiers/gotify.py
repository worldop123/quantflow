"""Gotify 通知渠道:自建服务器 REST API 推送。

``address`` 为 Gotify 应用 app_token(在 Gotify 创建应用后获得)。
``server_url`` 配置项为自建 Gotify 服务器地址(如 https://gotify.example.com)。

config 字段(来自 channels_config["gotify"],已解密):
    {
      "enabled": true,
      "address": "<app_token>",
      "server_url": "https://gotify.example.com"
    }

使用 ``httpx`` 异步 POST 到 ``{server_url}/message?token={app_token}``。
Gotify 成功返回 HTTP 200 + JSON 含 app message id。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)


class GotifyNotifier(Notifier):
    """Gotify 自建服务器通知渠道。"""

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @property
    def name(self) -> str:
        return "gotify"

    @property
    def available(self) -> bool:
        # app_token / server_url 来自用户偏好,非全局配置,故始终视为可用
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
        """向 Gotify 服务器推送消息(server_url + app_token)。"""
        cfg = config or {}
        server_url = str(cfg.get("server_url", "") or "").rstrip("/")
        if not server_url:
            logger.warning("Gotify 通知缺少 server_url user=%s,跳过", user_id)
            return False
        if not address:
            logger.warning("Gotify 通知缺少 app_token user=%s,跳过", user_id)
            return False

        # POST {server_url}/message?token={app_token},body 含 title / message / priority
        # 优先级:风控 / 强平类用 5(高),其余用 4(正常)
        priority = 5 if event_type in (
            "risk_circuit_break", "margin_call", "liquidation_warning"
        ) else 4
        payload = {
            "title": title[:256],
            "message": text[:4096],
            "priority": priority,
        }
        url = f"{server_url}/message"
        params = {"token": address}
        try:
            resp = await self._http.post(url, json=payload, params=params)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Gotify 通知异常 server=%s: %s", server_url, exc)
            return False
        # Gotify 成功返回 200 + 含 app/message id 的 JSON;失败返回 4xx + error
        if resp.status_code != 200 or "id" not in data:
            logger.warning(
                "Gotify 通知失败 status=%s error=%s body=%s",
                resp.status_code, data.get("error"), str(data)[:200],
            )
            return False
        return True

    async def close(self) -> None:
        await self._http.aclose()


__all__ = ["GotifyNotifier"]
