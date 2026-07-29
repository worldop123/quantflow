"""最大持仓敞口风控规则插件示例(单文件)。

本示例演示:
- 继承 RiskRulePlugin 实现 risk_rule 类型插件;
- 在 check() 中校验下单请求,返回 RiskCheckResult;
- 多维度风控:单笔金额上限 + 总敞口上限 + 单 symbol 集中度上限;
- 配置驱动:所有阈值可通过 config_schema 调整(前端渲染表单);
- 严重级别:info / warning / critical,前端按级别着色展示。

风控逻辑(教学用,生产可扩展):
1. 单笔金额超限 → critical 拦截;
2. 总敞口超限 → critical 拦截;
3. 单 symbol 集中度超限 → warning 拦截(可配置为 critical);
4. 全部通过 → info 通过。

可热加载:
    curl -X POST http://localhost:8000/api/v1/plugins/reload \
      -H "Authorization: Bearer <token>" \
      -d '{"plugin_path": "/app/plugins/external/max_position_risk_rule/main.py"}'
"""
from __future__ import annotations

import logging
from typing import Any

from plugins.base import (
    PluginMetadata,
    PluginState,
    PluginType,
    RiskCheckResult,
    RiskRulePlugin,
)

logger = logging.getLogger(__name__)


class MaxPositionRiskRulePlugin(RiskRulePlugin):
    """最大持仓敞口风控规则。

    check 行为:
    - 输入 order_request(含 symbol/side/amount/price)+ positions(当前持仓);
    - 计算下单后的预估总敞口与单 symbol 集中度;
    - 任一阈值超限 → passed=False,reason 含详细原因;
    - 全部通过 → passed=True。
    """

    metadata = PluginMetadata(
        name="max_position_risk_rule_example",
        version="0.1.0",
        type=PluginType.risk_rule,
        description="示例:多维度持仓风控(单笔上限+总敞口+集中度,教学用)",
        author="quantflow-docs",
        dependencies=[],
        display_name="最大持仓风控(示例)",
        display_name_en="Max Position Risk (Example)",
        category="风控",
        config_schema={
            "type": "object",
            "properties": {
                "max_single_order_usd": {
                    "type": "number",
                    "title": "单笔订单金额上限(USD)",
                    "minimum": 0,
                    "default": 50000.0,
                    "description": "单笔订单金额超过此值 → critical 拦截",
                },
                "max_total_exposure_usd": {
                    "type": "number",
                    "title": "总持仓敞口上限(USD)",
                    "minimum": 0,
                    "default": 500000.0,
                    "description": "下单后总敞口超过此值 → critical 拦截",
                },
                "max_single_symbol_pct": {
                    "type": "number",
                    "title": "单 symbol 集中度上限(%)",
                    "minimum": 0,
                    "maximum": 100,
                    "default": 30.0,
                    "description": "单 symbol 占总敞口比例上限,超过 → warning 拦截",
                },
                "concentration_severity": {
                    "type": "string",
                    "title": "集中度超限严重级别",
                    "enum": ["info", "warning", "critical"],
                    "default": "warning",
                    "description": "critical 时直接拦截,warning 时拦截但可被更高权限覆盖",
                },
            },
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._max_single_order_usd: float = 50000.0
        self._max_total_exposure_usd: float = 500000.0
        self._max_single_symbol_pct: float = 30.0
        self._concentration_severity: str = "warning"

    async def initialize(self, config: dict[str, Any]) -> None:
        self._config = dict(config)
        self._max_single_order_usd = float(
            config.get("max_single_order_usd", 50000.0)
        )
        self._max_total_exposure_usd = float(
            config.get("max_total_exposure_usd", 500000.0)
        )
        self._max_single_symbol_pct = float(
            config.get("max_single_symbol_pct", 30.0)
        )
        sev = str(config.get("concentration_severity", "warning"))
        if sev not in ("info", "warning", "critical"):
            sev = "warning"
        self._concentration_severity = sev
        logger.info(
            "MaxPositionRiskRule 初始化: max_single=$%s max_total=$%s "
            "max_pct=%.1f%% severity=%s",
            self._max_single_order_usd, self._max_total_exposure_usd,
            self._max_single_symbol_pct, self._concentration_severity,
        )

    async def start(self) -> None:
        self._set_state(PluginState.running)

    async def stop(self) -> None:
        self._set_state(PluginState.stopped)

    async def health_check(self) -> bool:
        return self._state == PluginState.running

    async def check(
        self,
        order_request: Any,
        positions: Any,
        config: dict[str, Any],
    ) -> RiskCheckResult:
        """对下单请求执行风控校验。

        Args:
            order_request: 订单请求,需含字段:
                - symbol: str
                - side: str (long/short)
                - amount: float (基础币数量)
                - price: float | None (None 表示市价单,用 ticker.last 兜底)
            positions: 当前持仓列表(list[Position]),每个 Position 至少含:
                - symbol: str
                - side: str
                - amount: float
                - entry_price: float
                - status: PositionStatus (open/closed)
            config: 运行期配置(覆盖 initialize 时注入的阈值)。

        Returns:
            RiskCheckResult:
            - passed=True, severity="info":全部通过;
            - passed=False, severity="critical":单笔金额超限或总敞口超限;
            - passed=False, severity=<concentration_severity>:单 symbol 集中度超限。
        """
        # 允许运行期覆盖阈值(config 优先级 > initialize 注入)
        max_single = float(config.get("max_single_order_usd", self._max_single_order_usd))
        max_total = float(config.get("max_total_exposure_usd", self._max_total_exposure_usd))
        max_pct = float(config.get("max_single_symbol_pct", self._max_single_symbol_pct))
        conc_sev = str(config.get("concentration_severity", self._concentration_severity))

        # 提取订单信息(容错:不同 schema)
        symbol = getattr(order_request, "symbol", None) or \
            (order_request.get("symbol") if isinstance(order_request, dict) else "")
        side = getattr(order_request, "side", None) or \
            (order_request.get("side") if isinstance(order_request, dict) else "long")
        amount = float(
            getattr(order_request, "amount", None)
            or (order_request.get("amount") if isinstance(order_request, dict) else 0)
            or 0
        )
        price = getattr(order_request, "price", None)
        if price is None and isinstance(order_request, dict):
            price = order_request.get("price")
        price = float(price) if price else 0.0

        # 1. 单笔金额校验
        order_usd = amount * price if price > 0 else 0.0
        if max_single > 0 and order_usd > max_single:
            return RiskCheckResult(
                passed=False,
                reason=(
                    f"单笔订单金额 ${order_usd:.2f} 超过上限 ${max_single:.2f}"
                    f"(symbol={symbol}, amount={amount}, price={price})"
                ),
                rule_name=self.metadata.name,
                severity="critical",
                details={
                    "check": "single_order_limit",
                    "order_usd": order_usd,
                    "limit": max_single,
                    "symbol": symbol,
                    "amount": amount,
                    "price": price,
                },
            )

        # 2. 总敞口校验(下单后预估)
        current_total = self._calc_total_exposure_usd(positions)
        projected_total = current_total + order_usd
        if max_total > 0 and projected_total > max_total:
            return RiskCheckResult(
                passed=False,
                reason=(
                    f"下单后总敞口 ${projected_total:.2f} 超过上限 ${max_total:.2f}"
                    f"(当前 ${current_total:.2f} + 本笔 ${order_usd:.2f})"
                ),
                rule_name=self.metadata.name,
                severity="critical",
                details={
                    "check": "total_exposure_limit",
                    "current_total": current_total,
                    "order_usd": order_usd,
                    "projected_total": projected_total,
                    "limit": max_total,
                },
            )

        # 3. 单 symbol 集中度校验
        symbol_exposure = self._calc_symbol_exposure_usd(positions, symbol) + order_usd
        if max_total > 0 and projected_total > 0:
            concentration_pct = (symbol_exposure / projected_total) * 100.0
            if concentration_pct > max_pct:
                return RiskCheckResult(
                    passed=False,
                    reason=(
                        f"单 symbol 集中度 {concentration_pct:.1f}% 超过上限 {max_pct:.1f}%"
                        f"(symbol={symbol}, 预估 ${symbol_exposure:.2f} / "
                        f"总 ${projected_total:.2f})"
                    ),
                    rule_name=self.metadata.name,
                    severity=conc_sev,
                    details={
                        "check": "concentration_limit",
                        "symbol": symbol,
                        "symbol_exposure": symbol_exposure,
                        "total_exposure": projected_total,
                        "concentration_pct": concentration_pct,
                        "limit_pct": max_pct,
                    },
                )

        # 4. 全部通过
        return RiskCheckResult(
            passed=True,
            reason=f"风控通过(symbol={symbol}, order_usd=${order_usd:.2f})",
            rule_name=self.metadata.name,
            severity="info",
            details={
                "order_usd": order_usd,
                "current_total": current_total,
                "projected_total": projected_total,
                "symbol_exposure": symbol_exposure,
            },
        )

    @staticmethod
    def _calc_total_exposure_usd(positions: Any) -> float:
        """计算当前所有开仓持仓的总敞口(USD)。

        复用 BaseStrategy._position_exposure_usd 的等价逻辑(避免循环导入,
        这里直接实现;生产环境可 from ai.rules.base_strategy import BaseStrategy)。
        """
        total = 0.0
        for p in positions or []:
            status = getattr(p, "status", None)
            status_val = getattr(status, "value", status)
            if str(status_val) != "open":
                continue
            try:
                amount = float(getattr(p, "amount", 0) or 0)
                entry = float(getattr(p, "entry_price", 0) or 0)
                total += amount * entry
            except (TypeError, ValueError):
                continue
        return total

    @staticmethod
    def _calc_symbol_exposure_usd(positions: Any, symbol: str) -> float:
        """计算指定 symbol 的开仓持仓敞口(USD)。"""
        total = 0.0
        for p in positions or []:
            if getattr(p, "symbol", None) != symbol:
                continue
            status = getattr(p, "status", None)
            status_val = getattr(status, "value", status)
            if str(status_val) != "open":
                continue
            try:
                amount = float(getattr(p, "amount", 0) or 0)
                entry = float(getattr(p, "entry_price", 0) or 0)
                total += amount * entry
            except (TypeError, ValueError):
                continue
        return total


__all__ = ["MaxPositionRiskRulePlugin"]
