"""飞书通知渠道插件(NotifierPlugin 适配器)。

纳入插件总线,供通用通知链调用。与 ``notifications.notifiers.feishu.FeishuNotifier``
共用 ``FeishuBotClient`` 与通知模板(``notifications.templates``)。

插件总线契约 ``send(channel, message) -> bool``:
- ``channel``:渠道标识,仅 ``"feishu"`` 有效,其余忽略返回 False。
- ``message``:字符串。两种形式:
  1. JSON 字符串,含 ``{"card": <飞书卡片 dict>}`` → 按交互卡片推送;
  2. JSON 字符串,含 ``{"event_type":..., "lang":..., "context":...}`` → 调模板
     ``render_card`` 渲染卡片后推送(与中英文通知系统共用模板);
  3. 纯文本 → 按文本消息推送。

配置缺失(群 webhook 与自建应用凭证均未配置)时 ``send`` 返回 False 并日志告警,
不 mock 假发送。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from plugins.base import NotifierPlugin, PluginMetadata, PluginState, PluginType

logger = logging.getLogger(__name__)


class FeishuNotifierPlugin(NotifierPlugin):
    """飞书通知渠道插件(插件总线适配器)。"""

    metadata = PluginMetadata(
        name="feishu_notifier",
        version="0.1.0",
        type=PluginType.notifier,
        description="飞书通知渠道:群 webhook 推送文本 / 交互卡片,与通知模板共用",
        author="cc",
        dependencies=[],
        config_schema={
            "type": "object",
            "properties": {},
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._client: Any = None  # FeishuBotClient,initialize 时获取单例

    # ---- 生命周期 ----

    async def initialize(self, config: dict[str, Any]) -> None:
        """初始化:注入配置,获取 FeishuBotClient 单例。"""
        self._config = dict(config)
        from feishu.bot_client import FeishuBotClient

        self._client = FeishuBotClient.get_instance()
        if not (self._client.webhook_configured or self._client.app_configured):
            logger.warning(
                "FeishuNotifierPlugin:飞书凭证未配置(群 webhook 与 app 凭证均缺失),"
                "send 将跳过并告警(不 mock)"
            )

    async def start(self) -> None:
        self._set_state(PluginState.running)

    async def stop(self) -> None:
        self._set_state(PluginState.stopped)

    async def health_check(self) -> bool:
        """健康检查:客户端存在且至少一种发送方式可用。"""
        if self._client is None:
            return False
        return self._client.webhook_configured or self._client.app_configured

    # ---- 发送 ----

    async def send(self, channel: str, message: str) -> bool:
        """向飞书推送消息。

        Args:
            channel:仅 ``"feishu"`` 有效。
            message:文本 / JSON 卡片 / JSON 模板渲染指令(见模块 docstring)。

        Returns:
            True 表示推送成功;配置缺失或推送失败返回 False(不 mock)。
        """
        if channel != "feishu":
            logger.warning("FeishuNotifierPlugin 仅支持 channel=feishu,收到 %s", channel)
            return False
        if self._client is None:
            logger.warning("FeishuNotifierPlugin 未初始化,跳过发送")
            return False
        if not (self._client.webhook_configured or self._client.app_configured):
            logger.warning("飞书凭证未配置,跳过推送(不 mock)")
            return False

        # 尝试解析 JSON,提取卡片或模板渲染指令
        content = self._resolve_content(message)
        return await self._push(content)

    def _resolve_content(self, message: str) -> Any:
        """将 message 解析为飞书推送内容(卡片 dict 或文本)。"""
        try:
            data = json.loads(message)
        except (json.JSONDecodeError, TypeError):
            # 纯文本
            return message

        if not isinstance(data, dict):
            return message

        # 1. 直接含 card → 用卡片
        if "card" in data and isinstance(data["card"], dict):
            from feishu.bot_client import card_to_webhook_body

            return card_to_webhook_body(data["card"])
        # 2. 模板渲染指令:event_type + lang + context
        if "event_type" in data:
            from notifications.templates import render_card

            event_type = str(data.get("event_type", "system.status"))
            lang = str(data.get("lang", "zh"))
            context = data.get("context") or {}
            card = render_card(event_type, lang, context)
            from feishu.bot_client import card_to_webhook_body

            return card_to_webhook_body(card)
        # 3. 兜底:原文本
        return message

    async def _push(self, content: Any) -> bool:
        """优先群 webhook 推送;卡片且自建应用可用时亦可,此处统一走 webhook 广播。"""
        return await self._client.send_via_webhook(content)


__all__ = ["FeishuNotifierPlugin"]
