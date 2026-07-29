"""WebSocket 实时推送桥接器(solo-013)。

将 ``notifications.emit_event`` 发出的业务事件桥接到 Redis pub/sub
``monitor:{tenant_id}`` 频道,前端 ``/monitor`` 页通过 WebSocket 订阅该频道
即可实时收到交易员状态变化 / AI 决策 / 风险告警 / 数据质量事件。

接入方式(非侵入式):
- 在 ``main.py`` lifespan 启动时调用 ``register_handler(bridge.handle_event)``
  把桥接器注册为 ``emit_event`` 的同步事件处理器;
- ``emit_event`` 在调用 ``NotificationBus`` 入队前会先调用所有已注册的 handler,
  桥接器在此处把事件转推到 Redis,与通知总线互不干扰。

频道命名(与 ``main.py`` ws_endpoint ``_is_allowed`` 白名单对齐):
- ``monitor:{tenant_id}``:仅本租户可订阅,前端 WS 已支持按 tid 过滤;
- 事件 payload 原样以 JSON 序列化后 ``redis.publish``,前端 ``WSMessage.data``
  字段拿到反序列化后的对象。

事件类型(从 ``trader_engine`` / ``execution_orchestrator`` / ``positions`` /
``risk`` / ``data_quality`` 等模块已发出的点分串,无需新增):
- ``trader.start`` / ``trader.stop`` / ``trader.pause`` / ``trader.error``
- ``ai.decision``(可执行最终决策,含 symbol / signal / model / reason)
- ``data.low_quality``(数据质量过低跳过决策)
- ``risk.*`` / ``position.*`` / ``trade.*`` / ``exception.recovery`` 等

性能:
- ``redis.publish`` 异步且非阻塞,单次 < 1ms;
- 桥接器异常被 ``emit_event`` 的 try/except 兜底吞掉(仅 warning 日志),
  绝不阻断主业务流程(决策 / 下单 / 风控)。
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

# 推送频道前缀(与 main.py ws_endpoint _is_allowed 白名单的 monitor: 前缀对齐)
_MONITOR_CHANNEL = "monitor:{tenant_id}"

# 桥接的事件类型白名单(避免无 tenant_id 的系统事件 / 内部心跳刷屏)。
# 凡是 emit_event 调用方在 payload 里带 tenant_id 的业务事件,均桥接。
# 不在白名单内的事件静默丢弃(只 debug 日志),避免泄露到前端。
_BRIDGED_EVENT_TYPES: frozenset[str] = frozenset({
    # 交易员生命周期
    "trader.start",
    "trader.stop",
    "trader.pause",
    "trader.resume",
    "trader.error",
    # AI 决策
    "ai.decision",
    "ai.analysis",
    "ai.evolution",
    # 数据质量
    "data.low_quality",
    "data.clean_failed",
    # 风控
    "risk.circuit_breaker.trip",
    "risk.circuit_breaker.reset",
    "risk.order.denied",
    "risk.order.adjusted",
    # 持仓 / 订单
    "position.loss_threshold",
    "position.margin_warning",
    "position.liquidation_warning",
    "trade.open",
    "trade.close",
    "trade.take_profit",
    "trade.stop_loss",
    # 幽灵巡检
    "ghost.untracked",
    "ghost.closed_not_synced",
    "ghost.mismatch",
    "ghost.takeover",
    # 系统异常恢复(便于前端展示实时 bug 修复提示)
    "exception.recovery",
    "system.status",
    "system_alert",
    "system.report",
})


class RealtimeBridge:
    """实时事件桥接器(单例)。

    通过 ``register_handler`` 注册到 ``notifications.emit_event`` 调用链,
    每个业务事件按 tenant_id 转推到 Redis ``monitor:{tid}`` 频道。

    单例语义:全局共享,由 ``main.py`` 在 lifespan 启动时调用
    ``register_handler(bridge.handle_event)`` 注册一次,无需手动停止
    (处理器是纯函数,无内部状态,随应用生命周期存在)。
    """

    _instance: RealtimeBridge | None = None

    def __init__(self) -> None:
        # 已发布事件计数(供运维巡检;不做强一致保证,简单 int 即可)
        self._published_count: int = 0
        self._dropped_count: int = 0
        self._registered: bool = False

    @classmethod
    def get_instance(cls) -> RealtimeBridge:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例(测试用)。"""
        cls._instance = None

    def register(self) -> None:
        """注册到 ``emit_event`` 调用链(幂等)。

        在 ``main.py`` lifespan 启动 NotificationBus 之后调用,确保
        ``emit_event`` 已可正常工作。多次调用安全(仅首次实际注册)。
        """
        if self._registered:
            return
        from notifications import register_handler

        register_handler(self.handle_event)
        self._registered = True
        logger.info(
            "RealtimeBridge 已注册到 emit_event,桥接事件类型 %d 种",
            len(_BRIDGED_EVENT_TYPES),
        )

    async def handle_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """事件处理器:把 emit_event 的事件转推到 Redis ``monitor:{tid}`` 频道。

        被 ``emit_event`` 调用,异常被外层 try/except 兜底吞掉
        (``notifications/__init__.py:60``),不会阻断通知总线。
        """
        # 白名单过滤:不在桥接列表的事件静默丢弃(避免刷屏)
        if event_type not in _BRIDGED_EVENT_TYPES:
            return

        tenant_id_raw = payload.get("tenant_id")
        if not tenant_id_raw:
            # 无 tenant_id 的事件无法路由到租户频道,丢弃
            return
        try:
            tenant_id = str(uuid.UUID(str(tenant_id_raw)))
        except (ValueError, TypeError):
            logger.debug(
                "[realtime] tenant_id 无效,跳过桥接 event=%s tid=%s",
                event_type, tenant_id_raw,
            )
            return

        # 构建前端友好的消息体:附 event_type / timestamp / 原始 payload
        # 前端 WSMessage.channel = "monitor:{tid}",data = {event_type, ...payload}
        message = {
            "event_type": event_type,
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            "payload": payload,
        }
        try:
            payload_json = json.dumps(message, default=str, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            self._dropped_count += 1
            logger.warning(
                "[realtime] 事件序列化失败 event=%s tid=%s: %s",
                event_type, tenant_id, exc,
            )
            return

        try:
            # 惰性导入避免循环依赖(realtime 可能在 Redis 客户端初始化前被调用)
            from common.redis_client import get_redis

            redis = get_redis()
            channel = _MONITOR_CHANNEL.format(tenant_id=tenant_id)
            await redis.publish(channel, payload_json)
            self._published_count += 1
            logger.debug(
                "[realtime] 桥接事件 event=%s tid=%s channel=%s",
                event_type, tenant_id, channel,
            )
        except Exception as exc:  # noqa: BLE001 - Redis 不可用不阻断主业务
            self._dropped_count += 1
            logger.warning(
                "[realtime] Redis 发布失败 event=%s tid=%s: %s",
                event_type, tenant_id, exc,
            )

    def stats(self) -> dict[str, int]:
        """返回桥接统计(供 admin 监控 / 调试用)。"""
        return {
            "published": self._published_count,
            "dropped": self._dropped_count,
            "registered": 1 if self._registered else 0,
        }


def get_realtime_bridge() -> RealtimeBridge:
    """获取 RealtimeBridge 单例(供 main.py lifespan 使用)。"""
    return RealtimeBridge.get_instance()


__all__ = ["RealtimeBridge", "get_realtime_bridge"]
