"""Bark 通知渠道:iOS 推送,URL 请求 / REST API。

``address`` 为 Bark 设备 device_key(在 Bark App 中显示)。
可选 ``server_url`` 配置项(自建 Bark 服务器地址,默认 https://api.day.app)。

config 字段(来自 channels_config["bark"],已解密):
    {
      "enabled": true,
      "address": "<device_key>",
      "server_url": "https://api.day.app"  # 可选,默认官方服务器
    }

使用 ``httpx`` 异步 POST JSON 到 ``{server_url}/push``。Bark 成功返回
HTTP 200 + JSON ``{"code": 200}``。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)

# Bark 官方服务器地址(用户未配置 server_url 时使用)
_DEFAULT_BARK_SERVER = "https://api.day.app"


class BarkNotifier(Notifier):
    """Bark iOS 推送通知渠道。"""

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @property
    def name(self) -> str:
        return "bark"

    @property
    def available(self) -> bool:
        # device_key 来自用户偏好(address),非全局配置,故始终视为可用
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
        """向 Bark 服务器推送通知(device_key + title + body)。"""
        if not address:
            logger.warning("Bark 通知缺少 device_key user=%s,跳过", user_id)
            return False

        cfg = config or {}
        server_url = str(cfg.get("server_url", "") or "").rstrip("/")
        if not server_url:
            server_url = _DEFAULT_BARK_SERVER

        # POST JSON 到 {server_url}/push,body 含 device_key / title / body
        payload = {
            "device_key": address,
            "title": title[:128],
            "body": text[:1000],
            # 级别:风控 / 强平类用 timeSensitive(时效性通知,穿透专注模式)
            "level": "timeSensitive" if event_type in (
                "risk_circuit_break", "margin_call", "liquidation_warning"
            ) else "active",
        }
        url = f"{server_url}/push"
        try:
            resp = await self._http.post(url, json=payload)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Bark 通知异常 server=%s: %s", server_url, exc)
            return False
        if resp.status_code != 200 or data.get("code") != 200:
            logger.warning(
                "Bark 通知失败 status=%s code=%s message=%s",
                resp.status_code, data.get("code"), data.get("message"),
            )
            return False
        return True

    async def close(self) -> None:
        await self._http.aclose()


__all__ = ["BarkNotifier"]
