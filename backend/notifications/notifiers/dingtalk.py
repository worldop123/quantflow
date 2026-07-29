"""钉钉通知渠道:群机器人 Webhook + 签名,Markdown 消息。

``address`` 为钉钉群机器人 webhook URL(含 access_token)。
可选 ``secret`` 配置项(加签密钥)用于开启"加签"安全设置时计算签名,
附加到 URL 的 timestamp / sign 参数。

config 字段(来自 channels_config["dingtalk"],已解密):
    {
      "enabled": true,
      "address": "https://oapi.dingtalk.com/robot/send?access_token=xxx",
      "secret": "SECxxx"  # 可选,加签密钥
    }

使用 ``httpx`` 异步发送。钉钉响应体含 errcode,0 表示成功。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
import urllib.parse
import uuid
from typing import Any

import httpx

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)


class DingTalkNotifier(Notifier):
    """钉钉群机器人通知渠道(Webhook + 加签,Markdown)。"""

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @property
    def name(self) -> str:
        return "dingtalk"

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
        """向钉钉群机器人 webhook 发送 Markdown 消息。"""
        if not address:
            logger.warning("钉钉通知缺少 webhook URL user=%s,跳过", user_id)
            return False

        cfg = config or {}
        secret = str(cfg.get("secret", "") or "")
        url = address
        # 加签:计算 timestamp + HMAC-SHA256 签名,追加到 URL
        if secret:
            timestamp = str(round(time.time() * 1000))
            string_to_sign = f"{timestamp}\n{secret}"
            hmac_code = hmac.new(
                secret.encode("utf-8"),
                string_to_sign.encode("utf-8"),
                digestmod=hashlib.sha256,
            ).digest()
            sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}timestamp={timestamp}&sign={sign}"

        # Markdown 消息:title 为消息列表标题,text 为正文(支持 markdown 语法)
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "title": title[:128],
                "text": f"## {title}\n\n{text}",
            },
        }
        try:
            resp = await self._http.post(url, json=payload)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("钉钉通知异常 url=%s: %s", address, exc)
            return False
        if resp.status_code != 200 or data.get("errcode") != 0:
            logger.warning(
                "钉钉通知失败 status=%s errcode=%s errmsg=%s",
                resp.status_code, data.get("errcode"), data.get("errmsg"),
            )
            return False
        return True

    async def close(self) -> None:
        await self._http.aclose()


__all__ = ["DingTalkNotifier"]
