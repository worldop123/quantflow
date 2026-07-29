"""飞书通知渠道:发送交互卡片。

复用 ``feishu.bot_client.FeishuBotClient``:
- 优先用自建应用消息 API(``send_card``)向用户 open_id 点对点发卡片;
- 自建应用凭证缺失时降级为群机器人 webhook 推送(``send_via_webhook``)。
两种方式均不可用时跳过并日志告警,不 mock。

``address`` 为接收者 open_id(点对点);为空则走群 webhook(广播)。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)


class FeishuNotifier(Notifier):
    """飞书通知渠道(交互卡片)。"""

    @property
    def name(self) -> str:
        return "feishu"

    @property
    def available(self) -> bool:
        # 群 webhook 或自建应用凭证任一可用即可发送
        from feishu.bot_client import FeishuBotClient

        client = FeishuBotClient.get_instance()
        return client.webhook_configured or client.app_configured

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
        """发送飞书通知(交互卡片优先,空卡片降级文本确保必达)。

        - ``card`` 含 ``elements`` 视为有效卡片 → 走 interactive 卡片消息(富 UI);
        - ``card`` 为空/无 elements → 降级为 text 消息(用 ``title`` + ``text`` 拼接),
          避免 Feishu API ``230099 parse card json err`` 导致通知丢失。
          覆盖 trader.start / trade.open 等事件无卡片模板时的通知场景。

        ``address`` 可为用户 open_id(``ou_``)或群 chat_id(``oc_``);
        bot_client._detect_receive_id_type 自动识别。
        """
        from feishu.bot_client import FeishuBotClient, card_to_webhook_body

        client = FeishuBotClient.get_instance()

        # 判断是否为有效卡片(必须含 elements,否则飞书 API 解析失败)
        has_card = bool(card and card.get("elements"))
        # 无卡片时拼接文本内容(title + text),确保通知必达
        if not has_card:
            text_content = f"{title}\n\n{text}" if title else text

        # 优先:有 address 且自建应用可用 → 点对点发送
        if address and client.app_configured:
            if has_card:
                ok = await client.send_card(address, card)
            else:
                ok = await client.send_message(address, "text", {"text": text_content})
            if ok:
                return True
            # 点对点失败则尝试群 webhook 兜底
            logger.warning(
                "飞书点对点发送失败 address=%s,尝试群 webhook 兜底", address
            )

        # 群 webhook 推送(广播)
        if client.webhook_configured:
            if has_card:
                body = card_to_webhook_body(card)
            else:
                body = {"msg_type": "text", "content": {"text": text_content}}
            return await client.send_via_webhook(body)

        logger.warning("飞书通知不可用(app 凭证与群 webhook 均未配置),跳过(不 mock)")
        return False


__all__ = ["FeishuNotifier"]
