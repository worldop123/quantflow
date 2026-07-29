"""通知渠道插件包(15 渠道)。

每个渠道实现 ``Notifier`` 抽象基类(``name`` / ``available`` / ``send``),
由 ``NotificationBus`` 按用户通道偏好调用。配置缺失的渠道 ``available=False``,
``get_notifiers`` 仍返回其实例但 ``send`` 会跳过并日志告警,绝不 mock 假发送。

内置渠道(15 种):
- ``in_app``:站内信(写 notifications 表)
- ``email``:SMTP 邮件
- ``feishu``:飞书(交互卡片,走 FeishuBotClient)
- ``telegram``:Telegram Bot
- ``webhook``:通用 Webhook(POST JSON)
- ``dingtalk``:钉钉群机器人(Webhook + 签名,Markdown)
- ``wechat_work``:企业微信群机器人(Webhook,Markdown)
- ``discord``:Discord Webhook(Embed)
- ``slack``:Slack Webhook(Block Kit)
- ``sms``:短信(阿里云 / 腾讯云)
- ``bark``:Bark(iOS 推送)
- ``pushover``:Pushover(REST API)
- ``pushbullet``:Pushbullet(REST API)
- ``gotify``:Gotify(自建服务器 REST API)
- ``apprise``:Apprise 统一网关(封装 Apprise 库,一个渠道接入 100+ 服务:
  Telegram/Slack/Discord/Bark/Pushover/Gotify/邮件/短信 等;库未安装时降级跳过)
"""

from __future__ import annotations

import abc
import logging
import uuid
from typing import Any

logger = logging.getLogger(__name__)


class Notifier(abc.ABC):
    """通知渠道基类。

    子类需实现:
    - ``name``:渠道标识(与 NotificationPreference.channels_config 键一致)。
    - ``available``:配置是否就绪(未配置时 send 跳过并告警)。
    - ``send``:向指定接收者发送通知,成功返回 True。

    send 参数说明:
    - tenant_id / user_id:接收者租户与用户(站内信按 user_id 落库)。
    - lang:渲染语言(zh / en),供渠道适配文案。
    - event_type:归一化后的事件类型(下划线形式,如 trade_open),站内信落库用。
    - title:已渲染标题。
    - text:已渲染纯文本正文(标题+正文)。
    - card:已渲染飞书卡片 dict(仅飞书通道使用,其余忽略)。
    - address:该渠道的接收地址(邮箱 / open_id / chat_id / webhook url /
      phone / device_key 等),来自 channels_config[channel]["address"]。
    - config:该渠道的完整配置 dict(已解密明文),供需要额外字段(如钉钉签名
      secret / Bark server_url / SMS provider)的渠道读取。旧调用方可省略。
    """

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """渠道标识。"""

    @property
    @abc.abstractmethod
    def available(self) -> bool:
        """配置是否就绪。"""

    @abc.abstractmethod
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
        """发送通知,成功返回 True。"""

    async def close(self) -> None:
        """释放资源(默认空实现)。"""


def get_notifiers() -> list[Notifier]:
    """实例化并返回全部内置渠道(惰性导入,配置缺失的渠道仍返回但 available=False)。"""
    # 惰性导入避免循环依赖与启动期副作用
    from notifications.notifiers.bark import BarkNotifier
    from notifications.notifiers.dingtalk import DingTalkNotifier
    from notifications.notifiers.discord import DiscordNotifier
    from notifications.notifiers.email import EmailNotifier
    from notifications.notifiers.feishu import FeishuNotifier
    from notifications.notifiers.gotify import GotifyNotifier
    from notifications.notifiers.in_app import InAppNotifier
    from notifications.notifiers.pushbullet import PushbulletNotifier
    from notifications.notifiers.pushover import PushoverNotifier
    from notifications.notifiers.slack import SlackNotifier
    from notifications.notifiers.sms import SmsNotifier
    from notifications.notifiers.telegram import TelegramNotifier
    from notifications.notifiers.wechat_work import WechatWorkNotifier
    from notifications.notifiers.webhook import WebhookNotifier
    # Apprise 统一网关(兜底,支持 100+ 服务;库未安装时 available=False 自动跳过)
    from notifications.apprise_notifier import AppriseNotifier

    return [
        InAppNotifier(),
        EmailNotifier(),
        FeishuNotifier(),
        TelegramNotifier(),
        WebhookNotifier(),
        DingTalkNotifier(),
        WechatWorkNotifier(),
        DiscordNotifier(),
        SlackNotifier(),
        SmsNotifier(),
        BarkNotifier(),
        PushoverNotifier(),
        PushbulletNotifier(),
        GotifyNotifier(),
        AppriseNotifier(),
    ]


__all__ = ["Notifier", "get_notifiers"]
