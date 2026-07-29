"""Bollinger Bands 布林带回测策略(均值回归)。

信号逻辑:
- 收盘价跌破下轨(价格被低估)→ 入场(买入);
- 收盘价突破上轨(价格被高估)→ 出场(卖出)。

依据:period=20 / std_dev=2.0 为布林带行业标准默认值(John Bollinger 原始设定),
在 config_schema.default 中明确定义;用户可通过 params 覆盖。指标计算优先 pandas-ta
(强制 talib=False 避免跨环境漂移),降级纯 Python(见 ``BacktestStrategy.compute_bbands``)。
"""

from __future__ import annotations

from typing import Any

from backtest.strategies.base import BacktestStrategy

# 布林带行业标准默认值(John Bollinger 原始设定:20 周期,2 倍标准差)
_DEFAULT_PERIOD = 20
_DEFAULT_STD_DEV = 2.0


class BollingerStrategy(BacktestStrategy):
    """布林带均值回归回测策略。"""

    name = "bollinger"
    description = "布林带策略:价格跌破下轨买入,突破上轨卖出(均值回归)"
    category = "mean_reversion"
    config_schema: dict[str, Any] = {
        "type": "object",
        "title": "布林带策略参数",
        "properties": {
            "period": {
                "type": "integer",
                "title": "布林带周期",
                "default": _DEFAULT_PERIOD,
                "minimum": 5,
                "maximum": 100,
            },
            "std_dev": {
                "type": "number",
                "title": "标准差倍数",
                "default": _DEFAULT_STD_DEV,
                "minimum": 0.5,
                "maximum": 5.0,
                "multipleOf": 0.1,
            },
        },
    }

    def generate_signals(
        self, closes: list[float], params: dict[str, Any]
    ) -> tuple[list[bool], list[bool]]:
        period = int(params.get("period", _DEFAULT_PERIOD))
        std_dev = float(params.get("std_dev", _DEFAULT_STD_DEV))

        upper, _middle, lower = self.compute_bbands(closes, period=period, std_dev=std_dev)
        entries = [False] * len(closes)
        exits = [False] * len(closes)
        for i, close in enumerate(closes):
            up = upper[i]
            lo = lower[i]
            if up is None or lo is None:
                continue
            if close <= lo:
                entries[i] = True
            elif close >= up:
                exits[i] = True
        return entries, exits


__all__ = ["BollingerStrategy"]
