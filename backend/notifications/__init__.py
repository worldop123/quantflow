"""通知模块:事件总线接入点。

对外暴露向后兼容的 ``emit_event`` / ``register_handler``(供风控 / 持仓 / 幽灵
巡检模块调用),内部桥接到 ``NotificationBus``(asyncio.Queue + worker + 重试)。

事件类型约定(点分字符串):
- ``trade.open`` / ``trade.close`` / ``trade.take_profit`` / ``trade.stop_loss``
- ``risk.circuit_breaker.trip`` / ``risk.circuit_breaker.reset``
- ``risk.order.denied`` / ``risk.order.adjusted``
- ``position.loss_threshold`` / ``position.margin_warning``
- ``position.liquidation_warning``
- ``ghost.untracked`` / ``ghost.closed_not_synced`` / ``ghost.mismatch``
- ``ghost.takeover``
- ``exception.recovery`` / ``system.status``

``emit_event`` 流程:
1. 日志记录(始终);
2. 调用已注册的同步事件处理器(``register_handler`` 注册,异常吞掉);
3. 若 payload 含 ``tenant_id``,封装 ``NotificationEvent`` 入 ``NotificationBus``
   队列(队列由 main.py lifespan 启动的 worker 消费)。无 tenant_id 的事件仅记录
   日志,不入队(无法路由接收者)。

事件总线异常绝不阻断主业务流程。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

logger = logging.getLogger(__name__)

# 已注册的同步事件处理器列表(向后兼容,供外部模块注册额外处理器)
_event_handlers: list[Any] = []


def register_handler(handler: Any) -> None:
    """注册事件处理器(向后兼容接口)。

    handler 需为 async callable(event_type: str, payload: dict) -> None。
    注册的处理器在 ``emit_event`` 时被调用(异常吞掉,不影响主流程与通知总线)。
    """
    _event_handlers.append(handler)


async def emit_event(event_type: str, payload: dict[str, Any]) -> None:
    """发送通知事件。

    1. 日志记录;
    2. 调用已注册的同步处理器(异常吞掉);
    3. payload 含 ``tenant_id`` 时封装 ``NotificationEvent`` 入通知总线队列。
    """
    logger.info("[notify:%s] %s", event_type, payload)

    # 调用已注册的同步处理器(向后兼容)
    for handler in list(_event_handlers):
        try:
            await handler(event_type, payload)
        except Exception as exc:  # noqa: BLE001 - 通知异常不阻断主流程
            logger.warning("通知处理器异常 event=%s err=%s", event_type, exc)

    # 桥接到 NotificationBus(需 tenant_id 才能路由接收者)
    tenant_id_raw = payload.get("tenant_id")
    if not tenant_id_raw:
        return
    try:
        tenant_id = uuid.UUID(str(tenant_id_raw))
    except (ValueError, TypeError):
        logger.warning("通知事件 tenant_id 无效,跳过入队: %s", tenant_id_raw)
        return

    # user_id 可选(指定接收用户);无则扇出到租户全部活跃用户
    user_id: uuid.UUID | None = None
    user_id_raw = payload.get("user_id")
    if user_id_raw:
        try:
            user_id = uuid.UUID(str(user_id_raw))
        except (ValueError, TypeError):
            user_id = None

    # 惰性导入避免循环依赖(emit_event 可能在 NotificationBus 启动前被调用)
    from notifications.event_bus import NotificationBus, NotificationEvent

    bus = NotificationBus.get_instance()
    event = NotificationEvent(
        event_type=event_type,
        tenant_id=tenant_id,
        payload=dict(payload),
        user_id=user_id,
    )
    bus.publish(event)


__all__ = ["emit_event", "register_handler"]
