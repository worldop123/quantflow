"""定期维护清理模块 (Periodic Maintenance & Cleanup)。

QF-S8-2026(2026-07-26):用户要求"系统后台增加定期清理数据清理缓存功能,
配置默认设置不用手动设置"。本模块在 main.py lifespan 启动 MaintenanceScheduler,
按 settings.maintenance_* 配置定时清理:

清理任务 (Cleanup Tasks):
- K 线数据:删除超过 retention_days 的 KlineRecord(按 open_time)
- 订单记录:删除超过 retention_days 的 Order(按 created_at)
- 通知投递日志:删除超过 retention_days 的 NotificationDeliveryLog
- 审计日志:删除超过 retention_days 的 AuditLog
- AI 决策日志:删除超过 retention_days 的 DecisionLog
- Redis 缓存:清理已知缓存 key 前缀(不动 KeyStore/Session)
- 临时文件:清理 backend/tmp 和 /tmp/quantflow-*

调度策略 (Scheduling):
- 每日触发一次(默认 UTC 03:00 = 北京 11:00,低峰期)
- 通过 settings.maintenance_run_hour / maintenance_run_minute 配置
- 异常自愈不中断循环

安全保证 (Safety):
- 只删除超过保留期的数据,绝不删活跃数据
- Redis 只清已知缓存前缀(market_data:*, cache:*, ticker:*),不动 KeyStore
- 临时文件只清 backend/tmp 和 /tmp/quantflow-*,不动其他目录
- 每次清理记录日志 + 通知管理员
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)


from maintenance.scheduler import MaintenanceScheduler, run_cleanup_now

__all__ = ["MaintenanceScheduler", "run_cleanup_now"]
