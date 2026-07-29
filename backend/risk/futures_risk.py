"""合约风控:杠杆限制、强平距离、资金费率异常,接入 :class:`risk.base.RiskEngine`。

风控规则(阈值可按租户 risk_level 覆盖):
- **杠杆上限**:开仓杠杆超过租户配置上限 → 否决(事前拦截);
- **强平距离**:当前价距强平价 < 阈值 → 告警(距离越近风险越高,< critical 阈值
  触发严重告警,建议减仓或追加保证金);
- **资金费率异常**:费率绝对值超阈值 → 告警(高费率侵蚀持仓收益,极端费率
  可能预示单边行情 / 现货溢价异常)。

接入方式:``FuturesRiskEngine`` 构造时注入可选 ``RiskEngine`` 实例,告警经
``raise_alert`` 外发,``evaluate`` 做综合放行。``RiskEngine`` 为 ``None`` 时仅返回
:class:`RiskAssessment`,不外发(保证可用性,不 mock)。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from risk.base import RiskAlert, RiskAssessment, RiskEngine, RiskLevel

logger = logging.getLogger(__name__)

__all__ = ["FuturesRiskConfig", "FuturesRiskEngine"]


# 按租户 risk_level 的默认杠杆上限映射
_DEFAULT_MAX_LEVERAGE_BY_LEVEL: dict[str, int] = {
    "low": 3,
    "medium": 10,
    "high": 25,
    "aggressive": 50,
}


@dataclass
class FuturesRiskConfig:
    """合约风控配置(按租户)。

    Attributes:
        max_leverage: 杠杆上限(倍)。
        liquidation_distance_warning: 强平距离告警阈值(相对当前价的比例,如 0.15=15%)。
        liquidation_distance_critical: 强平距离严重阈值(如 0.05=5%)。
        funding_rate_warning: 资金费率告警阈值(绝对值,如 0.001=0.1% per 8h)。
        funding_rate_critical: 资金费率严重阈值(如 0.003=0.3%)。
        max_position_notional_usd: 单仓位名义价值上限(USD)。
    """

    max_leverage: int = 10
    liquidation_distance_warning: float = 0.15
    liquidation_distance_critical: float = 0.05
    funding_rate_warning: float = 0.001
    funding_rate_critical: float = 0.003
    max_position_notional_usd: float = 100_000.0

    @classmethod
    def from_risk_level(cls, risk_level: str) -> FuturesRiskConfig:
        """按租户 risk_level 生成默认配置。"""
        max_lev = _DEFAULT_MAX_LEVERAGE_BY_LEVEL.get(risk_level, 10)
        return cls(max_leverage=max_lev)


class FuturesRiskEngine:
    """合约风控引擎。

    用法::

        engine = FuturesRiskEngine(risk_engine=risk_engine_instance)
        # 事前:开仓杠杆拦截
        assessment = await engine.check_new_order(tenant_id, leverage=30, config=config)
        if not assessment.approved:
            # 阻止开仓
        # 事中:持仓强平 / 费率监控
        assessment = await engine.evaluate_position(
            tenant_id, position_detail, current_price, funding_rate, config
        )
    """

    def __init__(self, risk_engine: RiskEngine | None = None) -> None:
        self._risk_engine = risk_engine

    # ---- 单项规则检查(同步,纯计算)----

    def check_leverage(self, leverage: int, config: FuturesRiskConfig) -> list[RiskAlert]:
        """检查杠杆是否超租户上限。"""
        if leverage > config.max_leverage:
            return [
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.critical,
                    category="futures_leverage",
                    message=f"杠杆 {leverage}x 超过租户上限 {config.max_leverage}x",
                    detail={"leverage": leverage, "limit": config.max_leverage},
                )
            ]
        return []

    def check_liquidation_distance(
        self,
        current_price: float,
        liquidation_price: float | None,
        side: str,
        config: FuturesRiskConfig,
    ) -> list[RiskAlert]:
        """检查当前价距强平价的距离。

        距离定义:|当前价 - 强平价| / 当前价。距离越小,被强平风险越高。
        多仓强平价在下方,空仓强平价在上方;用绝对值比例衡量,与方向无关。

        Args:
            current_price: 当前标记价 / 现价。
            liquidation_price: 强平价;``None`` 视为无强平风险(如全仓充足保证金)。
            side: 持仓方向 ``long`` / ``short`` / ``none``。
        """
        if liquidation_price is None or liquidation_price <= 0 or current_price <= 0:
            return []
        distance = abs(current_price - liquidation_price) / current_price
        alerts: list[RiskAlert] = []
        detail = {
            "current_price": current_price,
            "liquidation_price": liquidation_price,
            "side": side,
            "distance": distance,
        }
        if distance < config.liquidation_distance_critical:
            alerts.append(
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.critical,
                    category="futures_liquidation",
                    message=(
                        f"强平距离 {distance:.2%} 低于严重阈值 "
                        f"{config.liquidation_distance_critical:.2%}, imminent 强平风险"
                    ),
                    detail=detail,
                )
            )
        elif distance < config.liquidation_distance_warning:
            alerts.append(
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.warning,
                    category="futures_liquidation",
                    message=(
                        f"强平距离 {distance:.2%} 低于告警阈值 "
                        f"{config.liquidation_distance_warning:.2%}"
                    ),
                    detail=detail,
                )
            )
        return alerts

    def check_funding_rate(
        self, funding_rate: float | None, config: FuturesRiskConfig
    ) -> list[RiskAlert]:
        """检查资金费率是否异常(绝对值超阈值)。"""
        if funding_rate is None:
            return []
        rate = abs(funding_rate)
        detail = {"funding_rate": funding_rate, "abs_rate": rate}
        if rate >= config.funding_rate_critical:
            return [
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.critical,
                    category="futures_funding",
                    message=f"资金费率 {funding_rate:.4%} 超严重阈值 {config.funding_rate_critical:.4%}",
                    detail=detail,
                )
            ]
        if rate >= config.funding_rate_warning:
            return [
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.warning,
                    category="futures_funding",
                    message=f"资金费率 {funding_rate:.4%} 超告警阈值 {config.funding_rate_warning:.4%}",
                    detail=detail,
                )
            ]
        return []

    def check_position_size(
        self,
        notional_usd: float,
        config: FuturesRiskConfig,
    ) -> list[RiskAlert]:
        """检查单仓位名义价值是否超上限。"""
        if notional_usd > config.max_position_notional_usd:
            return [
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.critical,
                    category="futures_exposure",
                    message=(
                        f"仓位名义价值 {notional_usd:.2f} USD 超上限 "
                        f"{config.max_position_notional_usd:.2f} USD"
                    ),
                    detail={"notional": notional_usd, "limit": config.max_position_notional_usd},
                )
            ]
        return []

    # ---- 事前:开仓预检 ----

    async def check_new_order(
        self,
        tenant_id: uuid.UUID,
        leverage: int,
        config: FuturesRiskConfig,
        *,
        notional_usd: float = 0.0,
    ) -> RiskAssessment:
        """开仓前事前风控:杠杆 + 名义价值拦截。

        Args:
            tenant_id: 租户 id。
            leverage: 拟开仓杠杆。
            config: 合约风控配置。
            notional_usd: 拟开仓名义价值(USD);0 表示不检查仓位大小。

        Returns:
            :class:`RiskAssessment`。存在 critical 告警即 ``approved=False``。
        """
        alerts: list[RiskAlert] = []
        alerts.extend(self.check_leverage(leverage, config))
        if notional_usd > 0:
            alerts.extend(self.check_position_size(notional_usd, config))

        for a in alerts:
            a.tenant_id = tenant_id

        await self._dispatch_alerts(alerts)
        approved = not any(a.level == RiskLevel.critical for a in alerts)
        summary = f"开仓预检:杠杆 {leverage}x,告警 {len(alerts)} 条,{'放行' if approved else '否决'}"
        return RiskAssessment(approved=approved, alerts=alerts, summary=summary)

    # ---- 事中:持仓监控 ----

    async def evaluate_position(
        self,
        tenant_id: uuid.UUID,
        position_detail: dict[str, Any],
        current_price: float,
        funding_rate: float | None,
        config: FuturesRiskConfig,
    ) -> RiskAssessment:
        """持仓综合风控评估:强平距离 + 资金费率 + 仓位大小。

        Args:
            tenant_id: 租户 id。
            position_detail: 由 :meth:`execution.futures_adapter.FuturesAdapter.fetch_position_detail`
                返回的持仓详情字典(含 liquidation_price / side / leverage / collateral 等)。
            current_price: 当前标记价 / 现价。
            funding_rate: 当前资金费率(小数);``None`` 不检查。
            config: 合约风控配置。

        Returns:
            :class:`RiskAssessment`。
        """
        alerts: list[RiskAlert] = []
        side = str(position_detail.get("side", "none"))
        liq = position_detail.get("liquidation_price")
        alerts.extend(self.check_liquidation_distance(current_price, liq, side, config))
        alerts.extend(self.check_funding_rate(funding_rate, config))

        # 名义价值 = 合约数 × 标记价(近似;合约乘数各所不同,此处用 contracts × mark)
        contracts = position_detail.get("contracts") or 0.0
        mark = position_detail.get("mark_price") or current_price
        notional = float(contracts) * float(mark)
        if notional > 0:
            alerts.extend(self.check_position_size(notional, config))

        for a in alerts:
            a.tenant_id = tenant_id

        await self._dispatch_alerts(alerts)
        approved = not any(a.level == RiskLevel.critical for a in alerts)
        summary = (
            f"持仓评估:{side} 仓位={contracts} 强平距离="
            f"{(abs(current_price - (liq or current_price)) / current_price):.2%}"
            f" 费率={funding_rate},告警 {len(alerts)} 条,{'放行' if approved else '需处置'}"
        )

        # 委托 RiskEngine 综合评估
        if self._risk_engine is not None:
            try:
                ctx = {
                    "position": position_detail,
                    "current_price": current_price,
                    "funding_rate": funding_rate,
                    "alerts": [
                        {"category": a.category, "level": a.level.value, "message": a.message}
                        for a in alerts
                    ],
                }
                engine_assessment = await self._risk_engine.evaluate(
                    tenant_id, "futures_position", ctx
                )
                approved = approved and engine_assessment.approved
                alerts.extend(engine_assessment.alerts)
            except Exception as e:  # noqa: BLE001
                logger.warning("RiskEngine 综合评估异常,沿用本地结论: %s", e)

        return RiskAssessment(approved=approved, alerts=alerts, summary=summary)

    # ---- 事中:批量持仓监控 ----

    async def evaluate_positions(
        self,
        tenant_id: uuid.UUID,
        positions: list[dict[str, Any]],
        funding_rates: dict[str, float | None],
        mark_prices: dict[str, float],
        config: FuturesRiskConfig,
    ) -> list[RiskAssessment]:
        """批量评估多个持仓(用于持仓看板巡检)。

        Args:
            tenant_id: 租户 id。
            positions: 持仓详情字典列表。
            funding_rates: ``{symbol: funding_rate}`` 字典。
            mark_prices: ``{symbol: current_price}`` 字典。
            config: 合约风控配置。

        Returns:
            每个持仓一个 :class:`RiskAssessment`。
        """
        results: list[RiskAssessment] = []
        for p in positions:
            symbol = p.get("symbol", "")
            price = mark_prices.get(symbol) or p.get("mark_price") or 0.0
            rate = funding_rates.get(symbol)
            results.append(
                await self.evaluate_position(tenant_id, p, price, rate, config)
            )
        return results

    # ---- 内部 ----

    async def _dispatch_alerts(self, alerts: list[RiskAlert]) -> None:
        """外发告警;RiskEngine 未注入或外发失败仅记日志,不阻断评估。"""
        if not alerts or self._risk_engine is None:
            return
        for a in alerts:
            try:
                await self._risk_engine.raise_alert(a)
            except Exception as e:  # noqa: BLE001
                logger.warning("合约风控告警外发失败 category=%s err=%s", a.category, e)
