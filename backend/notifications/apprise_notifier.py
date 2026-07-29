"""Apprise 统一抽象层:封装 Apprise 库作为通知渠道兜底。

Apprise(https://github.com/caronc/apprise)是一个统一通知库,支持 100+ 通知
服务(Telegram / Slack / Discord / Bark / Pushover / Gotify / 邮件 / 短信 等),
用户只需配置一个 Apprise 格式的 URL 列表即可统一发送,无需逐渠道适配。

用法:
    notifier = AppriseNotifier(["tgram://bot_token/chat_id",
                                "bark://device_key@api.day.app",
                                "gotifys://gotify.example.com/app_token"])
    await notifier.send(title="标题", body="正文")

作为通知器的兜底:用户可在通知偏好中配置 ``apprise`` 通道,``address`` 为
Apprise URL(多个用逗号或空格分隔),由本类统一发送。

Apprise 库未安装时降级:``AppriseNotifier.available`` 返回 False,
``send`` 跳过并日志告警,不 mock。
"""

from __future__ import annotations

import logging
from typing import Any

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)

# 尝试导入 apprise,未安装时降级(available=False,send 跳过)
try:
    import apprise as _apprise_module  # type: ignore[import-untyped]
    _APPRISE_AVAILABLE = True
except ImportError:  # pragma: no cover - 仅在未安装 apprise 时触发
    _apprise_module = None
    _APPRISE_AVAILABLE = False
    logger.info("apprise 库未安装,AppriseNotifier 将降级跳过(不影响其他渠道)")


class AppriseNotifier(Notifier):
    """Apprise 统一通知渠道(兜底,支持 100+ 服务)。

    ``address`` 为一个或多个 Apprise URL(逗号 / 空格 / 换行分隔),
    如 ``"tgram://bot_token/chat_id,bark://key@api.day.app"``。
    Apprise 库未安装时 ``available=False``,``send`` 跳过并告警。
    """

    def __init__(self) -> None:
        # Apprise 实例在每次 send 时按 URL 重新构建(避免跨用户共享状态)
        self._urls: list[str] = []

    @property
    def name(self) -> str:
        return "apprise"

    @property
    def available(self) -> bool:
        # 依赖 apprise 库是否安装;URL 来自用户偏好(send 时校验)
        return _APPRISE_AVAILABLE

    async def send(
        self,
        *,
        tenant_id: Any,
        user_id: Any,
        lang: str,
        event_type: str,
        title: str,
        text: str,
        card: dict[str, Any],
        address: str,
        config: dict[str, Any] | None = None,
    ) -> bool:
        """通过 Apprise 向 address(URL 列表)统一发送通知。"""
        if not _APPRISE_AVAILABLE:
            logger.warning("apprise 库未安装,Apprise 通知跳过(不 mock)")
            return False
        if not address:
            logger.warning("Apprise 通知缺少 URL user=%s,跳过", user_id)
            return False

        # 解析 URL 列表(支持逗号 / 空格 / 换行分隔)
        urls = _parse_apprise_urls(address)
        if not urls:
            logger.warning("Apprise 通知无有效 URL user=%s,跳过", user_id)
            return False

        # 构建 Apprise 实例并添加 URL
        client = _apprise_module.Apprise()
        for url in urls:
            if not client.add(url):
                logger.warning("Apprise URL 添加失败(格式无效): %s", url)

        if len(client) == 0:
            logger.warning("Apprise 无可用 URL(全部格式无效)user=%s", user_id)
            return False

        # Apprise.notify 为同步阻塞调用,放入线程池避免阻塞事件循环
        import asyncio
        try:
            ok = await asyncio.to_thread(
                client.notify, body=text[:4096], title=title[:200]
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Apprise 通知异常: %s", exc)
            return False
        if not ok:
            logger.warning("Apprise 通知发送失败(部分或全部 URL 失败)user=%s", user_id)
            return False
        return True

    async def close(self) -> None:
        # Apprise 实例每次 send 重建,无需释放持久资源
        pass


def _parse_apprise_urls(address: str) -> list[str]:
    """解析 Apprise URL 列表(支持逗号 / 空格 / 换行分隔)。

    Apprise URL 形如 ``schema://user:pass@host:port/path?key=value``,
    不可简单按空格拆分(URL 内可能含空格编码)。此处按换行与逗号拆分,
    兼容用户在配置中以逗号或换行分隔多个 URL 的场景。
    """
    if not address:
        return []
    # 按换行拆分,再按逗号拆分(逗号在 URL 中罕见)
    parts: list[str] = []
    for line in address.splitlines():
        for chunk in line.split(","):
            url = chunk.strip()
            if url:
                parts.append(url)
    return parts


__all__ = ["AppriseNotifier"]
