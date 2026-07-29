"""站内信渠道:写 notifications 表。

始终可用(无外部配置依赖),由 NotificationBus 按用户偏好调用。
每条站内信含类型 / 标题 / 内容 / 语言 / 已读标记。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)


class InAppNotifier(Notifier):
    """站内信通知渠道(写 DB)。"""

    @property
    def name(self) -> str:
        return "in_app"

    @property
    def available(self) -> bool:
        # 站内信依赖 DB,始终视为可用(DB 故障由 send 异常捕获)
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
        """写入一条 notifications 记录。"""
        from common.db import AsyncSessionLocal
        from common.models import Notification
        from common.rls import set_tenant_id

        try:
            async with AsyncSessionLocal() as session:
                # 进入租户上下文,RLS 仅允许写本租户数据
                await set_tenant_id(session, tenant_id)
                # title 字段上限 255,超出截断避免 DB 报错
                safe_title = title[:255] if len(title) > 255 else title
                # content 字段上限 4096
                safe_content = text[:4096] if len(text) > 4096 else text
                notif = Notification(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    type="system_status",  # 实际类型由 event_bus 调用方覆盖
                    title=safe_title,
                    content=safe_content,
                    lang=lang,
                    is_read=False,
                )
                session.add(notif)
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("站内信写入失败 tenant=%s user=%s: %s", tenant_id, user_id, exc)
            return False
        return True


__all__ = ["InAppNotifier"]
