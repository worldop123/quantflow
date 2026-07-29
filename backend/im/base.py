"""IM 渠道抽象基类与数据类。

定义跨渠道(飞书 / Telegram / …)的统一契约。具体渠道实现 adapter:

- ``IMChannel``:发送消息 / 卡片、处理入站事件的抽象基类。
- ``IMMessage``:统一消息表示(channel / chat_id / text / raw_payload)。
- ``IMSession``:多步引导会话状态机的抽象基类(如新增交易员分步采集)。

注:飞书代码已成熟运行,此处**不重构飞书现有代码**(避免回归风险)。本抽象层
仅供未来新 IM 渠道复用;Telegram 当前直接实现完整四件套,后续可按需迁移为
``IMChannel`` 子类。
"""

from __future__ import annotations

import abc
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class IMessage:
    """统一消息表示(渠道无关)。

    Attributes:
        channel:渠道名(feishu / telegram / …)。
        chat_id:会话标识(飞书 open_id / Telegram chat_id)。
        text:文本内容(已去标签 / 去格式化)。
        raw_payload:原始事件负载(渠道专属结构,供回调处理使用)。
        user_id:已绑定用户 ID(未绑定时为 None)。
        tenant_id:已绑定租户 ID(未绑定时为 None)。
    """

    channel: str
    chat_id: str
    text: str
    raw_payload: dict[str, Any] = field(default_factory=dict)
    user_id: uuid.UUID | None = None
    tenant_id: uuid.UUID | None = None


class IMChannel(abc.ABC):
    """IM 渠道抽象基类。

    子类需实现 ``name`` 属性与 ``send_message`` / ``send_card`` /
    ``handle_incoming`` 异步方法。凭证缺失时各方法应返回 False / 空,绝不 mock。
    """

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """渠道标识(feishu / telegram / …)。"""

    @property
    @abc.abstractmethod
    def available(self) -> bool:
        """渠道是否可用(凭证已配置且总开关开启)。"""

    @abc.abstractmethod
    async def send_message(
        self, chat_id: str, text: str, **kwargs: Any
    ) -> bool:
        """向指定会话发送文本消息。"""

    @abc.abstractmethod
    async def send_card(
        self, chat_id: str, card: dict[str, Any], **kwargs: Any
    ) -> bool:
        """向指定会话发送卡片(渠道专属结构,如飞书交互卡片 / Telegram InlineKeyboard)。"""

    @abc.abstractmethod
    async def handle_incoming(self, payload: dict[str, Any]) -> dict[str, Any]:
        """处理入站事件(webhook 回调或长轮询拉取的 update)。

        Returns:
            响应体(供 webhook HTTP 响应使用);无响应返回空 dict。
        """


class IMSession(abc.ABC):
    """多步引导会话状态机抽象基类。

    典型场景:用户发送 "新增交易员" 后进入采集流程,分步采集交易所 / 交易类型 /
    币种 / 资金 / 策略 / 模型 / 风险等级,全部完成后调 ``TraderEngine.create_trader``。
    """

    @abc.abstractmethod
    async def start_create_trader(
        self, chat_id: str, lang: str = "zh"
    ) -> dict[str, Any]:
        """进入新增交易员引导流程,返回首步提示。"""

    @abc.abstractmethod
    async def handle(
        self,
        chat_id: str,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        text: str,
    ) -> dict[str, Any] | None:
        """处理会话内输入。

        Returns:
            - dict 表示已处理并产出回复;
            - None 表示当前不在会话中,交由指令路由处理即时指令。
        """

    @abc.abstractmethod
    async def cancel(self, chat_id: str) -> None:
        """取消当前会话(回 IDLE)。"""


__all__ = ["IMChannel", "IMessage", "IMSession"]
