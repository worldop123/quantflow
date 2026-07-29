"""风控引擎接口契约。

本模块仅定义 ``RiskEngine`` 协议与告警 / 评估结果数据结构,**不提供实现**。
实际的 ``RiskEngine`` 由风控子代理实现(事前 / 事中 / 事后风控、敞口与回撤
限制、熔断等),合约风控(``risk.futures_risk``)与期权风控(``options.risk``)
按本协议调用其能力。

设计要点:
- 使用 ``typing.Protocol`` 定义鸭子类型接口,风控子代理的实现无需继承,
  只要满足方法签名即可被注入;
- ``RiskAlert`` 为统一的告警载体,落地审计 / 告警通道由实现方决定;
- 风控引擎实例通过构造注入到 ``FuturesRiskEngine`` / ``OptionsRiskEngine``,
  为 ``None`` 时仅记录日志不外发,保证可用性。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol, runtime_checkable


class RiskLevel(str, Enum):
    """风险告警级别。"""

    info = "info"  # 提示
    warning = "warning"  # 警告
    critical = "critical"  # 严重(需立即处置)


@dataclass
class RiskAlert:
    """统一风险告警载体。

    Attributes:
        tenant_id: 租户 id(RLS 隔离)。
        level: 告警级别。
        category: 告警类别,如 ``futures_leverage`` / ``futures_liquidation``
            / ``futures_funding`` / ``options_greek`` / ``options_exposure``。
        message: 人类可读告警信息(中文)。
        detail: 结构化明细(指标值 / 阈值 / 持仓快照等),供审计与面板展示。
        timestamp: 告警时间(UTC)。
    """

    tenant_id: uuid.UUID
    level: RiskLevel
    category: str
    message: str
    detail: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=lambda: datetime.now(tz=timezone.utc))


@dataclass
class RiskAssessment:
    """风控评估结果。

    ``approved=False`` 表示否决(应阻止对应操作);``True`` 表示放行。
    ``alerts`` 携带本次评估产生的所有告警,供调用方记录 / 展示。
    """

    approved: bool
    alerts: list[RiskAlert] = field(default_factory=list)
    summary: str = ""


@runtime_checkable
class RiskEngine(Protocol):
    """风控引擎接口契约(由风控子代理实现)。

    合约 / 期权风控模块通过本协议向风控引擎:
    - ``raise_alert``:外发告警(写入审计 / 触发通知通道);
    - ``evaluate``:对给定类别与上下文做综合评估,返回是否放行 + 告警列表。
    """

    async def raise_alert(self, alert: RiskAlert) -> None:
        """外发一条风险告警。"""
        ...

    async def evaluate(
        self,
        tenant_id: uuid.UUID,
        category: str,
        context: dict[str, Any],
    ) -> RiskAssessment:
        """对指定类别 / 上下文做综合风控评估。"""
        ...


__all__ = ["RiskLevel", "RiskAlert", "RiskAssessment", "RiskEngine"]
