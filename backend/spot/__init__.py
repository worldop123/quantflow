"""现货执行层(orchestrator 之外的现货专用辅助)。

本包封装现货交易特有的辅助逻辑(合约/期权不适用),供策略与执行层共享。

模块:
- ``profit_calculator``:现货小利润校验(扣费后净利润估算)。
  设计为纯函数,可单测,被 ``ai.rules.spot_low_buy_high_sell`` 等策略在
  卖出决策前调用,确保只在扣费后净利润 > 阈值时才执行。

与 Solo-009 关系:本模块由 Solo-010 提前共建,Solo-009 后续可直接复用与扩展
(例如在 ``spot_trader`` 执行链路中调用 ``estimate_net_profit`` 做最终门控)。
"""

from __future__ import annotations

from spot.profit_calculator import (
    FeeEstimate,
    ProfitCheckResult,
    ProfitEstimate,
    estimate_net_profit,
    should_execute,
)

__all__ = [
    "FeeEstimate",
    "ProfitCheckResult",
    "ProfitEstimate",
    "estimate_net_profit",
    "should_execute",
]
