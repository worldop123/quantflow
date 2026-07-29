"""定期报告生成器 (Periodic Report Generator)。

QF-S5-2026(2026-07-26):用户要求"通知全面详细,增加日报/时报/周报等"。
本模块聚合系统数据(交易员/订单/AI决策/通知/错误/系统健康),渲染为多渠道
通知(站内信+邮件+飞书+Telegram),按配置定时推送给租户管理员。

报告类型 (Report Types):
- hourly:  每小时 :05 分触发,汇总过去 1 小时运营状况
- daily:   每天 08:00 触发,汇总过去 24 小时运营+盈亏
- weekly:  每周一 09:00 触发,汇总过去 7 天趋势
- monthly: 每月 1 号 10:00 触发,汇总过去 30 天全局表现

调度策略 (Scheduling):
- 使用 asyncio 单任务循环 + 5 分钟校验间隔,避免引入 APScheduler 重依赖
- 每次循环检查"当前时间是否匹配某报告类型的触发分钟/小时"
- 触发后异步执行,异常自愈不中断循环

配置 (Configuration):
- settings.report_hourly_enabled / report_daily_enabled /
  report_weekly_enabled / report_monthly_enabled(默认全 True)
- settings.report_hourly_minute(默认 5,即 :05 分)
- settings.report_daily_hour(默认 8,即 08:00)
- admin API 可手动触发:POST /api/v1/notifications/reports/{type}/trigger

数据源 (Data Sources):
- Trader 表:活跃/停止/错误交易员数
- Order 表:订单数/成交额/买卖分布
- DecisionLog 表:AI 决策数/动作分布
- NotificationDeliveryLog 表:通知送达率/错误率
- 系统健康:Redis 连接/交易所连接/LLM 调用统计
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.background_tasks import spawn_background
from common.db import AsyncSessionLocal
from common.models import (
    DecisionLog,
    NotificationDeliveryLog,
    Order,
    Trader,
    TraderStatus,
)

logger = logging.getLogger(__name__)

ReportType = Literal["hourly", "daily", "weekly", "monthly"]

# 各报告类型的中文标题前缀
_REPORT_TITLE_PREFIX: dict[ReportType, str] = {
    "hourly": "【时报】",
    "daily": "【日报】",
    "weekly": "【周报】",
    "monthly": "【月报】",
}

# 各报告类型的回溯窗口
_REPORT_WINDOW: dict[ReportType, timedelta] = {
    "hourly": timedelta(hours=1),
    "daily": timedelta(days=1),
    "weekly": timedelta(days=7),
    "monthly": timedelta(days=30),
}


# ---------------- 报告数据采集 ----------------


async def _collect_metrics(
    session: AsyncSession,
    tenant_id: UUID | None,
    since: datetime,
    until: datetime,
) -> dict[str, Any]:
    """采集报告期内的系统指标。

    tenant_id 为 None 时采集全局(跨租户),否则只采集该租户。
    所有查询异常吞掉返回 0,确保报告永不因查询失败崩溃。
    """
    metrics: dict[str, Any] = {
        "window_start": since.isoformat(),
        "window_end": until.isoformat(),
        "traders": {"total": 0, "running": 0, "stopped": 0, "error": 0},
        "orders": {
            "total": 0,
            "filled": 0,
            "buy": 0,
            "sell": 0,
            "volume_usdt": Decimal("0"),
        },
        "ai_decisions": {
            "total": 0,
            "buy": 0,
            "sell": 0,
            "hold": 0,
            "close": 0,
        },
        "notifications": {"sent": 0, "delivered": 0, "failed": 0},
    }

    # 交易员状态
    try:
        t_base = select(Trader)
        if tenant_id is not None:
            t_base = t_base.where(Trader.tenant_id == tenant_id)
        result = await session.execute(t_base)
        traders = result.scalars().all()
        metrics["traders"]["total"] = len(traders)
        for t in traders:
            status = t.status or TraderStatus.stopped
            if status == TraderStatus.running:
                metrics["traders"]["running"] += 1
            elif status == TraderStatus.error:
                metrics["traders"]["error"] += 1
            else:
                metrics["traders"]["stopped"] += 1
    except Exception as exc:  # noqa: BLE001
        logger.warning("报告采集 traders 失败: %s", exc)

    # 订单统计(窗口内)
    try:
        o_stmt = select(
            func.count(Order.id).label("total"),
            func.count(Order.id).filter(Order.status == "filled").label("filled"),
            func.count(Order.id).filter(Order.side == "buy").label("buy"),
            func.count(Order.id).filter(Order.side == "sell").label("sell"),
        ).where(Order.created_at >= since, Order.created_at < until)
        if tenant_id is not None:
            o_stmt = o_stmt.where(Order.tenant_id == tenant_id)
        result = await session.execute(o_stmt)
        row = result.one()
        metrics["orders"]["total"] = row.total or 0
        metrics["orders"]["filled"] = row.filled or 0
        metrics["orders"]["buy"] = row.buy or 0
        metrics["orders"]["sell"] = row.sell or 0
    except Exception as exc:  # noqa: BLE001
        logger.warning("报告采集 orders 失败: %s", exc)

    # AI 决策统计(DecisionLog 用 timestamp 列,action 存在 decision_json JSONB)
    try:
        d_stmt = select(
            func.count(DecisionLog.id).label("total"),
        ).where(DecisionLog.timestamp >= since, DecisionLog.timestamp < until)
        if tenant_id is not None:
            d_stmt = d_stmt.where(DecisionLog.tenant_id == tenant_id)
        result = await session.execute(d_stmt)
        metrics["ai_decisions"]["total"] = result.scalar() or 0

        # 动作分布:从 decision_json JSONB 提取 action 字段(PostgreSQL ->> 语法)
        if metrics["ai_decisions"]["total"] > 0:
            action_expr = DecisionLog.decision_json["action"].astext
            a_stmt = (
                select(
                    action_expr.label("action"),
                    func.count(DecisionLog.id).label("cnt"),
                )
                .where(
                    DecisionLog.timestamp >= since,
                    DecisionLog.timestamp < until,
                )
                .group_by(action_expr)
            )
            if tenant_id is not None:
                a_stmt = a_stmt.where(DecisionLog.tenant_id == tenant_id)
            result = await session.execute(a_stmt)
            for action, cnt in result.all():
                action_str = (action or "hold").lower()
                if action_str in metrics["ai_decisions"]:
                    metrics["ai_decisions"][action_str] = cnt
    except Exception as exc:  # noqa: BLE001
        logger.warning("报告采集 ai_decisions 失败: %s", exc)

    # 通知送达统计(NotificationDeliveryLog.status: success/failed/retrying)
    try:
        n_stmt = select(
            func.count(NotificationDeliveryLog.id).label("sent"),
            func.count(NotificationDeliveryLog.id).filter(
                NotificationDeliveryLog.status == "success"
            ).label("delivered"),
            func.count(NotificationDeliveryLog.id).filter(
                NotificationDeliveryLog.status == "failed"
            ).label("failed"),
        ).where(
            NotificationDeliveryLog.created_at >= since,
            NotificationDeliveryLog.created_at < until,
        )
        if tenant_id is not None:
            n_stmt = n_stmt.where(NotificationDeliveryLog.tenant_id == tenant_id)
        result = await session.execute(n_stmt)
        row = result.one()
        metrics["notifications"]["sent"] = row.sent or 0
        metrics["notifications"]["delivered"] = row.delivered or 0
        metrics["notifications"]["failed"] = row.failed or 0
    except Exception as exc:  # noqa: BLE001
        logger.warning("报告采集 notifications 失败: %s", exc)

    return metrics


# ---------------- 报告渲染 ----------------


def _render_report(
    report_type: ReportType,
    metrics: dict[str, Any],
    tenant_name: str = "全局",
) -> tuple[str, str]:
    """渲染报告标题+正文(中文)。

    返回 (title, body),供 emit_event payload 使用。
    """
    prefix = _REPORT_TITLE_PREFIX[report_type]
    window = _REPORT_WINDOW[report_type]
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    t = metrics["traders"]
    o = metrics["orders"]
    d = metrics["ai_decisions"]
    n = metrics["notifications"]

    # 送达率
    delivery_rate = "—"
    if n["sent"] > 0:
        rate = (n["delivered"] / n["sent"]) * 100
        delivery_rate = f"{rate:.1f}%"

    # 决策分布
    decision_dist = (
        f"买入 {d['buy']} / 卖出 {d['sell']} / "
        f"持有 {d['hold']} / 平仓 {d['close']}"
    )

    body = (
        f"报告类型:{prefix.strip('【】')} ({window.days}天{window.seconds // 3600}小时)\n"
        f"生成时间:{now_str}\n"
        f"统计范围:{tenant_name}\n"
        f"窗口:{metrics['window_start']} → {metrics['window_end']}\n"
        f"\n📊 交易员状态\n"
        f"  总数:{t['total']}  运行中:{t['running']}  "
        f"已停止:{t['stopped']}  错误:{t['error']}\n"
        f"\n📈 订单统计\n"
        f"  总订单:{o['total']}  已成交:{o['filled']}\n"
        f"  买入:{o['buy']}  卖出:{o['sell']}\n"
        f"\n🤖 AI 决策\n"
        f"  总决策数:{d['total']}\n"
        f"  分布:{decision_dist}\n"
        f"\n🔔 通知送达\n"
        f"  发送:{n['sent']}  送达:{n['delivered']}  失败:{n['failed']}\n"
        f"  送达率:{delivery_rate}\n"
    )

    # 周报/月报追加趋势提示
    if report_type in ("weekly", "monthly"):
        body += (
            f"\n💡 趋势建议\n"
            f"  - 若错误交易员 > 0,建议检查 API Key 与持仓保护配置\n"
            f"  - 若通知失败率 > 10%,建议检查飞书/Telegram 配置\n"
            f"  - 若 AI 决策中持有占比 > 70%,建议复核策略参数\n"
        )

    title = f"{prefix}QuantFlow {tenant_name} 运营报告"
    return title, body


# ---------------- 报告触发 ----------------


async def generate_and_send_report(
    report_type: ReportType,
    tenant_id: UUID | None = None,
    tenant_name: str = "全局",
) -> dict[str, Any]:
    """生成并发送一份报告。

    1. 采集窗口内指标;
    2. 渲染报告文本;
    3. 通过 emit_event("system.report") 发送给租户管理员(或全局超管)。

    返回 {title, body, metrics} 供 API 响应/日志记录。
    """
    from notifications import emit_event  # 惰性导入避免循环

    until = datetime.now(timezone.utc)
    since = until - _REPORT_WINDOW[report_type]

    async with AsyncSessionLocal() as session:
        metrics = await _collect_metrics(session, tenant_id, since, until)

    title, body = _render_report(report_type, metrics, tenant_name)

    payload: dict[str, Any] = {
        "report_type": report_type,
        "title": title,
        "body": body,
        "window_start": since.isoformat(),
        "window_end": until.isoformat(),
        "tenant_name": tenant_name,
        "metrics_summary": {
            "traders_running": metrics["traders"]["running"],
            "orders_total": metrics["orders"]["total"],
            "orders_filled": metrics["orders"]["filled"],
            "ai_decisions": metrics["ai_decisions"]["total"],
            "notifications_sent": metrics["notifications"]["sent"],
            "delivery_rate": (
                f"{(metrics['notifications']['delivered'] / max(1, metrics['notifications']['sent'])) * 100:.1f}%"
            ),
        },
    }
    if tenant_id is not None:
        payload["tenant_id"] = str(tenant_id)

    # 通过通知总线分发(system.report 事件类型)
    try:
        await emit_event("system.report", payload)
        logger.info(
            "报告已发送 type=%s tenant=%s title=%s",
            report_type,
            tenant_name,
            title,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("报告发送失败 type=%s err=%s", report_type, exc)

    return {"title": title, "body": body, "metrics": metrics}


# ---------------- 调度器 ----------------


class ReportScheduler:
    """报告调度器(单例)。

    5 分钟校验一次,匹配当前时间与各报告类型的触发时点。
    触发后异步执行,异常自愈不中断循环。
    """

    _instance: "ReportScheduler | None" = None
    _task: asyncio.Task[None] | None = None
    _last_trigger: dict[str, str] = {}  # {report_type: "YYYY-MM-DD HH:00"} 上次触发键

    @classmethod
    def get_instance(cls) -> "ReportScheduler":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def is_running(cls) -> bool:
        return cls._instance is not None and cls._instance._task is not None and not cls._instance._task.done()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop())
        logger.info("ReportScheduler 已启动(5 分钟校验间隔)")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        """主循环:每 5 分钟校验一次是否到达报告触发时点。"""
        while True:
            try:
                await asyncio.sleep(300)  # 5 分钟
                await self._check_and_trigger()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("ReportScheduler 循环异常(自愈继续): %s", exc)

    async def _check_and_trigger(self) -> None:
        """检查当前时间是否匹配任一报告类型触发时点,匹配则异步触发。"""
        from common.config import settings

        now = datetime.now(timezone.utc)

        # 时报:每小时的 :05 分
        if (
            getattr(settings, "report_hourly_enabled", True)
            and now.minute == getattr(settings, "report_hourly_minute", 5)
        ):
            trigger_key = f"hourly-{now.strftime('%Y-%m-%d %H')}"
            if self._last_trigger.get("hourly") != trigger_key:
                self._last_trigger["hourly"] = trigger_key
                spawn_background(
                    self._trigger_for_all_tenants("hourly"),
                    name="report-hourly",
                )

        # 日报:每天 08:00 UTC
        if (
            getattr(settings, "report_daily_enabled", True)
            and now.hour == getattr(settings, "report_daily_hour", 8)
            and now.minute == 0
        ):
            trigger_key = f"daily-{now.strftime('%Y-%m-%d')}"
            if self._last_trigger.get("daily") != trigger_key:
                self._last_trigger["daily"] = trigger_key
                spawn_background(
                    self._trigger_for_all_tenants("daily"),
                    name="report-daily",
                )

        # 周报:每周一 09:00 UTC(weekday() == 0)
        if (
            getattr(settings, "report_weekly_enabled", True)
            and now.weekday() == 0
            and now.hour == 9
            and now.minute == 0
        ):
            trigger_key = f"weekly-{now.strftime('%Y-%m-%d')}"
            if self._last_trigger.get("weekly") != trigger_key:
                self._last_trigger["weekly"] = trigger_key
                spawn_background(
                    self._trigger_for_all_tenants("weekly"),
                    name="report-weekly",
                )

        # 月报:每月 1 号 10:00 UTC
        if (
            getattr(settings, "report_monthly_enabled", True)
            and now.day == 1
            and now.hour == 10
            and now.minute == 0
        ):
            trigger_key = f"monthly-{now.strftime('%Y-%m')}"
            if self._last_trigger.get("monthly") != trigger_key:
                self._last_trigger["monthly"] = trigger_key
                spawn_background(
                    self._trigger_for_all_tenants("monthly"),
                    name="report-monthly",
                )

    async def _trigger_for_all_tenants(self, report_type: ReportType) -> None:
        """为所有租户生成并发送报告。

        先发全局报告(tenant_id=None),再逐租户发(若有多个租户)。
        异常自愈,不影响其他租户。
        """
        try:
            # 全局报告(发给超管)
            await generate_and_send_report(report_type, tenant_id=None, tenant_name="全局")
        except Exception as exc:  # noqa: BLE001
            logger.warning("全局 %s 报告生成失败: %s", report_type, exc)

        # 逐租户报告(从 DB 查询所有租户)
        # 2026-07-26 CLEAN-15:修复 AttributeError bug —— 此前
        # `select(Tenant).where(Tenant.is_active == True)` 引用不存在的字段
        # (Tenant 模型只有 id/name/slug/plan/created_at,无 is_active;
        # is_active 在 User 模型上),抛 AttributeError 被外层 except 吞掉,
        # 导致逐租户 hourly/daily/monthly 报告**全部不发送**(只有全局报告发)。
        # Tenant 创建即视为活跃(无 deactivated 状态概念),直接查全部。
        try:
            from common.models import Tenant

            async with AsyncSessionLocal() as session:
                result = await session.execute(select(Tenant))
                tenants = result.scalars().all()
                for tenant in tenants:
                    try:
                        await generate_and_send_report(
                            report_type,
                            tenant_id=tenant.id,
                            tenant_name=tenant.name or str(tenant.id)[:8],
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "租户 %s %s 报告生成失败: %s",
                            tenant.id,
                            report_type,
                            exc,
                        )
        except Exception as exc:  # noqa: BLE001
            logger.warning("逐租户 %s 报告分发失败: %s", report_type, exc)


__all__ = [
    "ReportScheduler",
    "ReportType",
    "generate_and_send_report",
]
