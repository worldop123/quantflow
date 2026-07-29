"""RSI 回测策略(均值回归)。

信号逻辑:
- RSI < oversold(超卖)→ 入场(买入);
- RSI > overbought(超买)→ 出场(卖出)。

依据:RSI 默认参数与 ``settings.rsi_default_*`` 对齐(零硬编码);
指标计算优先 pandas-ta,降级纯 Python(见 ``BacktestStrategy.compute_rsi``)。
"""

from __future__ import annotations

from typing import Any

from backtest.strategies.base import BacktestStrategy
from common.config import settings


class RSIStrategy(BacktestStrategy):
    """RSI 超买超卖回测策略。"""

    name = "rsi"
    description = "RSI 超买超卖策略:RSI 低于超卖线买入,高于超买线卖出(均值回归)"
    category = "mean_reversion"
    # config_schema default 引用 settings,零硬编码(模块导入时求值,与 .env 一致)
    config_schema: dict[str, Any] = {
        "type": "object",
        "title": "RSI 策略参数",
        "properties": {
            "period": {
                "type": "integer",
                "title": "RSI 周期",
                "default": settings.rsi_default_period,
                "minimum": 2,
                "maximum": 100,
            },
            "oversold": {
                "type": "number",
                "title": "超卖阈值",
                "default": settings.rsi_default_oversold,
                "minimum": 0.0,
                "maximum": 50.0,
            },
            "overbought": {
                "type": "number",
                "title": "超买阈值",
                "default": settings.rsi_default_overbought,
                "minimum": 50.0,
                "maximum": 100.0,
            },
        },
    }

    def generate_signals(
        self, closes: list[float], params: dict[str, Any]
    ) -> tuple[list[bool], list[bool]]:
        period = int(params.get("period", settings.rsi_default_period))
        oversold = float(params.get("oversold", settings.rsi_default_oversold))
        overbought = float(params.get("overbought", settings.rsi_default_overbought))

        rsi_series = self.compute_rsi(closes, period=period)
        entries = [False] * len(closes)
        exits = [False] * len(closes)
        for i, rsi in enumerate(rsi_series):
            if rsi is None:
                continue
            if rsi < oversold:
                entries[i] = True
            elif rsi > overbought:
                exits[i] = True
        return entries, exits


__all__ = ["RSIStrategy"]
