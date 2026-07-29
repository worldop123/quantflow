"""IM(即时通讯)渠道抽象层。

定义跨渠道(飞书 / Telegram / 未来新渠道)的统一抽象基类,供后续新 IM 渠道
实现复用。当前飞书与 Telegram 已各自实现完整四件套(不强行重构飞书现有代码
以避免回归风险),本抽象层仅作为契约约束,新接入的 IM 渠道应实现这些基类。

子模块:
- ``base``:抽象基类 ``IMChannel`` / 数据类 ``IMMessage`` / 抽象基类 ``IMSession``。
"""

from __future__ import annotations

from im.base import IMChannel, IMessage, IMSession

__all__ = ["IMChannel", "IMessage", "IMSession"]
