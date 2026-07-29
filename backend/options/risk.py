"""期权风控:Greek 限制、敞口、保证金,接入 :class:`risk.base.RiskEngine`。

风控规则(均可按租户配置覆盖默认阈值):
- **Greek 限制**:组合总 Delta / Vega / Gamma / Theta 超过上限告警 / 否决;
- **敞口限制**:期权名义价值(notional = 标的价 × 张数 × 合约乘数)超上限告警;
- **保证金限制**:卖方义务腿所需保证金超过可用余额否决;
- **单腿集中度**:单一合约 / 单一到期日持仓占比过高告警。

接入方式:``OptionsRiskEngine`` 在构造时注入可选的 ``RiskEngine`` 实例;评估中
产生的告警通过 ``RiskEngine.raise_alert`` 外发,``RiskEngine.evaluate`` 做综合
放行决策。``RiskEngine`` 为 ``None`` 时仅返回 :class:`RiskAssessment`,不外发
(保证可用性,不 mock 数据)。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from risk.base import RiskAlert, RiskAssessment, RiskEngine, RiskLevel

logger = logging.getLogger(__name__)

__all__ = [
    "GreeksLimit",
    "OptionsRiskConfig",
    "OptionsRiskEngine",
    "OptionPositionWithGreeks",
]

# 默认 Greek 限制(可按租户 risk_level 覆盖)
_DEFAULT_MAX_DELTA: float = 10.0  # 总 Delta(等价标的币数量)
_DEFAULT_MAX_VEGA: float = 5000.0  # 总 Vega(每 1.0 波动率,USD)
_DEFAULT_MAX_GAMMA: float = 0.5  # 总 Gamma
_DEFAULT_MAX_THETA: float = 2000.0  # 总 Theta(每年,USD;正数表示衰减上限)
_DEFAULT_MAX_NOTIONAL_USD: float = 100_000.0  # 名义价值上限
_DEFAULT_MAX_MARGIN_USD: float = 50_000.0  # 保证金占用上限


@dataclass
class GreeksLimit:
    """单租户 Greek 限制阈值。"""

    max_delta: float = _DEFAULT_MAX_DELTA
    max_vega: float = _DEFAULT_MAX_VEGA
    max_gamma: float = _DEFAULT_MAX_GAMMA
    max_theta: float = _DEFAULT_MAX_THETA  # 取绝对值比较


@dataclass
class OptionsRiskConfig:
    """期权风控配置(按租户)。

    Attributes:
        greeks_limit: Greek 限制。
        max_notional_usd: 组合名义价值上限(USD)。
        max_margin_usd: 卖方保证金占用上限(USD)。
        single_contract_pct: 单一合约持仓占组合名义价值比例上限。
        single_expiry_pct: 单一到期日持仓占组合名义价值比例上限。
    """

    greeks_limit: GreeksLimit = field(default_factory=GreeksLimit)
    max_notional_usd: float = _DEFAULT_MAX_NOTIONAL_USD
    max_margin_usd: float = _DEFAULT_MAX_MARGIN_USD
    single_contract_pct: float = 0.25
    single_expiry_pct: float = 0.40


@dataclass
class OptionPositionWithGreeks:
    """带 Greeks 的期权持仓快照(风控评估输入)。

    Attributes:
        symbol: 期权合约符号。
        option_type: ``call`` / ``put``。
        side: ``buy`` / ``sell``(买方 / 卖方)。
        amount: 持仓张数(正数)。
        strike: 行权价。
        expiry: 到期日 ISO 字符串。
        mark_price: 标记价(期权价格)。
        underlying_price: 标的现价。
        contract_size: 合约乘数(每张对应标的数量,Deribit 期权为 1)。
        delta/gamma/theta/vega/rho: 单持仓方向加权后的总 Greek(已含买卖方向)。
        margin_required: 该持仓所需保证金(卖方为正,买方为权利金已付故为 0)。
    """

    symbol: str
    option_type: str
    side: str
    amount: float
    strike: float
    expiry: str
    mark_price: float
    underlying_price: float
    contract_size: float = 1.0
    delta: float = 0.0
    gamma: float = 0.0
    theta: float = 0.0
    vega: float = 0.0
    rho: float = 0.0
    margin_required: float = 0.0

    @property
    def notional_usd(self) -> float:
        """名义价值 = 标的价 × 张数 × 合约乘数。"""
        return self.underlying_price * self.amount * self.contract_size


class OptionsRiskEngine:
    """期权风控引擎。

    用法::

        engine = OptionsRiskEngine(risk_engine=risk_engine_instance)
        assessment = await engine.evaluate_portfolio(
            tenant_id, positions, config, available_margin_usd=50000
        )
        if not assessment.approved:
            # 阻止开仓 / 触发减仓
            ...
    """

    def __init__(self, risk_engine: RiskEngine | None = None) -> None:
        self._risk_engine = risk_engine

    # ---- 规则检查(同步,纯计算)----

    def check_greek_limits(
        self, total_greeks: dict[str, float], limit: GreeksLimit
    ) -> list[RiskAlert]:
        """检查组合总 Greek 是否超限(返回告警列表,tenant_id 留空由调用方填充)。"""
        alerts: list[RiskAlert] = []
        delta = total_greeks.get("delta", 0.0)
        vega = total_greeks.get("vega", 0.0)
        gamma = total_greeks.get("gamma", 0.0)
        theta = total_greeks.get("theta", 0.0)

        if abs(delta) > limit.max_delta:
            alerts.append(
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.warning,
                    category="options_greek",
                    message=f"组合 Delta {delta:.4f} 超过上限 {limit.max_delta}",
                    detail={"greek": "delta", "value": delta, "limit": limit.max_delta},
                )
            )
        if abs(vega) > limit.max_vega:
            alerts.append(
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.warning,
                    category="options_greek",
                    message=f"组合 Vega {vega:.4f} 超过上限 {limit.max_vega}",
                    detail={"greek": "vega", "value": vega, "limit": limit.max_vega},
                )
            )
        if abs(gamma) > limit.max_gamma:
            alerts.append(
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.warning,
                    category="options_greek",
                    message=f"组合 Gamma {gamma:.6f} 超过上限 {limit.max_gamma}",
                    detail={"greek": "gamma", "value": gamma, "limit": limit.max_gamma},
                )
            )
        if abs(theta) > limit.max_theta:
            alerts.append(
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.warning,
                    category="options_greek",
                    message=f"组合 Theta {theta:.4f} 超过上限 {limit.max_theta}",
                    detail={"greek": "theta", "value": theta, "limit": limit.max_theta},
                )
            )
        return alerts

    def check_exposure(
        self,
        positions: list[OptionPositionWithGreeks],
        config: OptionsRiskConfig,
    ) -> list[RiskAlert]:
        """检查名义价值敞口与集中度。"""
        alerts: list[RiskAlert] = []
        total_notional = sum(p.notional_usd for p in positions)
        if total_notional > config.max_notional_usd:
            alerts.append(
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.critical,
                    category="options_exposure",
                    message=f"组合名义价值 {total_notional:.2f} USD 超过上限 {config.max_notional_usd}",
                    detail={"total_notional": total_notional, "limit": config.max_notional_usd},
                )
            )

        if total_notional > 0:
            # 单一合约集中度
            by_contract: dict[str, float] = {}
            by_expiry: dict[str, float] = {}
            for p in positions:
                by_contract[p.symbol] = by_contract.get(p.symbol, 0.0) + p.notional_usd
                by_expiry[p.expiry] = by_expiry.get(p.expiry, 0.0) + p.notional_usd
            for sym, val in by_contract.items():
                if val / total_notional > config.single_contract_pct:
                    alerts.append(
                        RiskAlert(
                            tenant_id=uuid.UUID(int=0),
                            level=RiskLevel.warning,
                            category="options_exposure",
                            message=f"单一合约 {sym} 占比 {val / total_notional:.1%} 超限",
                            detail={"contract": sym, "pct": val / total_notional,
                                    "limit": config.single_contract_pct},
                        )
                    )
            for exp, val in by_expiry.items():
                if val / total_notional > config.single_expiry_pct:
                    alerts.append(
                        RiskAlert(
                            tenant_id=uuid.UUID(int=0),
                            level=RiskLevel.warning,
                            category="options_exposure",
                            message=f"单一到期日 {exp} 占比 {val / total_notional:.1%} 超限",
                            detail={"expiry": exp, "pct": val / total_notional,
                                    "limit": config.single_expiry_pct},
                        )
                    )
        return alerts

    def check_margin(
        self,
        positions: list[OptionPositionWithGreeks],
        available_margin_usd: float,
        config: OptionsRiskConfig,
    ) -> list[RiskAlert]:
        """检查卖方保证金占用。"""
        alerts: list[RiskAlert] = []
        required = sum(p.margin_required for p in positions if p.side == "sell")
        if required > config.max_margin_usd:
            alerts.append(
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.critical,
                    category="options_margin",
                    message=f"保证金占用 {required:.2f} USD 超过上限 {config.max_margin_usd}",
                    detail={"required": required, "limit": config.max_margin_usd},
                )
            )
        if required > available_margin_usd:
            alerts.append(
                RiskAlert(
                    tenant_id=uuid.UUID(int=0),
                    level=RiskLevel.critical,
                    category="options_margin",
                    message=f"保证金占用 {required:.2f} USD 超过可用余额 {available_margin_usd:.2f}",
                    detail={"required": required, "available": available_margin_usd},
                )
            )
        return alerts

    # ---- 综合评估(异步,接入 RiskEngine)----

    @staticmethod
    def aggregate_greeks(
        positions: list[OptionPositionWithGreeks],
    ) -> dict[str, float]:
        """汇总持仓 Greeks(各持仓 Greek 已含方向加权,直接求和)。"""
        totals = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}
        for p in positions:
            totals["delta"] += p.delta
            totals["gamma"] += p.gamma
            totals["theta"] += p.theta
            totals["vega"] += p.vega
            totals["rho"] += p.rho
        return totals

    async def evaluate_portfolio(
        self,
        tenant_id: uuid.UUID,
        positions: list[OptionPositionWithGreeks],
        config: OptionsRiskConfig,
        *,
        available_margin_usd: float = 0.0,
    ) -> RiskAssessment:
        """综合评估期权组合风险,外发告警并返回放行结论。

        评估流程:
        1. 汇总组合 Greeks,检查 Greek 限制;
        2. 检查名义价值敞口与集中度;
        3. 检查卖方保证金占用;
        4. 通过 ``RiskEngine.raise_alert`` 外发所有告警;
        5. 任一 critical 告警 -> ``approved=False``;否则放行。

        Args:
            tenant_id: 租户 id。
            positions: 带 Greeks 的持仓快照列表。
            config: 期权风控配置。
            available_margin_usd: 可用保证金(USD)。

        Returns:
            :class:`RiskAssessment`,含告警列表与放行结论。
        """
        total_greeks = self.aggregate_greeks(positions)
        alerts: list[RiskAlert] = []
        alerts.extend(self.check_greek_limits(total_greeks, config.greeks_limit))
        alerts.extend(self.check_exposure(positions, config))
        alerts.extend(self.check_margin(positions, available_margin_usd, config))

        # 填充真实 tenant_id
        for a in alerts:
            a.tenant_id = tenant_id

        # 外发告警
        if self._risk_engine is not None:
            for a in alerts:
                try:
                    await self._risk_engine.raise_alert(a)
                except Exception as e:  # noqa: BLE001 - 告警外发失败不阻断评估
                    logger.warning("期权风控告警外发失败 category=%s err=%s", a.category, e)

        # 放行结论:存在 critical 即否决
        approved = not any(a.level == RiskLevel.critical for a in alerts)
        summary = (
            f"组合 Delta={total_greeks['delta']:.3f} Vega={total_greeks['vega']:.2f} "
            f"Gamma={total_greeks['gamma']:.5f} Theta={total_greeks['theta']:.2f},"
            f"告警 {len(alerts)} 条,{'放行' if approved else '否决'}"
        )

        # 委托 RiskEngine 做最终综合评估(若注入)
        if self._risk_engine is not None:
            try:
                ctx = {
                    "total_greeks": total_greeks,
                    "position_count": len(positions),
                    "total_notional": sum(p.notional_usd for p in positions),
                    "alerts": [
                        {"category": a.category, "level": a.level.value, "message": a.message}
                        for a in alerts
                    ],
                }
                engine_assessment = await self._risk_engine.evaluate(
                    tenant_id, "options_portfolio", ctx
                )
                # 引擎结论与本地结论取更严格(任一否决即否决)
                approved = approved and engine_assessment.approved
                alerts.extend(engine_assessment.alerts)
            except Exception as e:  # noqa: BLE001 - 引擎异常不阻断本地评估
                logger.warning("RiskEngine 综合评估异常,沿用本地结论: %s", e)

        return RiskAssessment(approved=approved, alerts=alerts, summary=summary)

    # ---- 单笔开仓预检 ----

    async def check_new_position(
        self,
        tenant_id: uuid.UUID,
        current_positions: list[OptionPositionWithGreeks],
        new_position: OptionPositionWithGreeks,
        config: OptionsRiskConfig,
        *,
        available_margin_usd: float = 0.0,
    ) -> RiskAssessment:
        """单笔新开仓预检:把拟开仓腿并入现有组合后评估。

        用于开仓前事前风控。返回 ``approved=False`` 时应阻止开仓。
        """
        merged = list(current_positions) + [new_position]
        return await self.evaluate_portfolio(
            tenant_id, merged, config, available_margin_usd=available_margin_usd
        )
