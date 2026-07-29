"""实时推送桥接层(solo-013)。

将 ``notifications.emit_event`` 已发出的业务事件(trader.* / ai.decision /
risk.* / data.low_quality 等)桥接到 Redis pub/sub ``monitor:{tenant_id}``
频道,供前端 ``/monitor`` 实时监控页通过 WebSocket 订阅消费。

设计原则(与项目保护约束对齐):
- 非侵入式:通过 ``register_handler`` 注册处理器,不修改 ``trader_engine`` /
  ``model_router`` / ``event_bus`` 等业务模块,完全旁路;
- 安全:频道按 JWT ``tid`` 过滤(在 ``main.py`` 的 ``_is_allowed`` 白名单中
  新增 ``monitor:`` 前缀),拒绝跨租户订阅;
- 健壮:Redis 不可用 / 序列化失败仅 debug 日志,绝不阻断主业务;
- 可观测:每个事件桥接时记录 debug 日志,便于前端联调。

事件 payload 在前端 ``WSMessage.data`` 字段中携带,前端按 ``event_type``
分发到不同 UI 组件(交易员卡片 / 决策流 / 错误告警)。
"""

from realtime.ws_manager import RealtimeBridge, get_realtime_bridge

__all__ = ["RealtimeBridge", "get_realtime_bridge"]
