"""Pushover 通知渠道:REST API 推送。

``address`` 为 Pushover 用户 user_key。
``app_token`` 配置项为应用 token(每个应用独立,在 Pushover 官网创建)。

config 字段(来自 channels_config["pushover"],已解密):
    {
      "enabled": true,
      "address": "<user_key>",
      "app_token": "<api_token>"
    }

使用 ``httpx`` 异步 POST 到 https://api.pushover.net/1/messages.json。
Pushover 成功返回 HTTP 200 + JSON ``{"status":1}``。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)

_PUSHOVER_API_URL = "https://api.pushover.net/1/messages.json"


class PushoverNotifier(Notifier):
    """Pushover REST API 通知渠道。"""

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @property
    def name(self) -> str:
        return "pushover"

    @property
    def available(self) -> bool:
        # user_key / app_token 来自用户偏好,非全局配置,故始终视为可用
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
        """向 Pushover API 推送消息(user_key + app_token)。"""
        if not address:
            logger.warning("Pushover 通知缺少 user_key user=%s,跳过", user_id)
            return False
        cfg = config or {}
        app_token = str(cfg.get("app_token", "") or "")
        if not app_token:
            logger.warning("Pushover 通知缺少 app_token user=%s,跳过", user_id)
            return False

        # 表单数据:token / user / message / title
        # 优先级:风控 / 强平类用 emergency(2),其余正常(0)
        priority = 2 if event_type in (
            "risk_circuit_break", "margin_call", "liquidation_warning"
        ) else 0
        payload = {
            "token": app_token,
            "user": address,
            "title": title[:100],
            "message": text[:1024],
            "priority": str(priority),
        }
        # emergency 优先级需 retry / expire 参数
        if priority == 2:
            payload["retry"] = "60"
            payload["expire"] = "3600"
        try:
            resp = await self._http.post(_PUSHOVER_API_URL, data=payload)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Pushover 通知异常: %s", exc)
            return False
        if resp.status_code != 200 or data.get("status") != 1:
            errors = data.get("errors", [])
            logger.warning(
                "Pushover 通知失败 status=%s errors=%s", resp.status_code, errors
            )
            return False
        return True

    async def close(self) -> None:
        await self._http.aclose()


__all__ = ["PushoverNotifier"]
