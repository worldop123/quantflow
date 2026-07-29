"""SMA 双均线交叉回测策略(趋势跟随)。

信号逻辑:
- 短期 SMA 上穿长期 SMA(金叉)→ 入场(买入);
- 短期 SMA 下穿长期 SMA(死叉)→ 出场(卖出)。

依据:fast=10 / slow=30 为双均线交叉策略行业标准默认值,在 config_schema.default
中明确定义(非散落魔法数字);用户可通过 params 覆盖。指标计算优先 pandas-ta,
降级纯 Python(见 ``BacktestStrategy.compute_sma``)。
"""

from __future__ import annotations

from typing import Any

from backtest.strategies.base import BacktestStrategy

# 双均线交叉策略行业标准默认值(fast=10 / slow=30)
_DEFAULT_FAST_PERIOD = 10
_DEFAULT_SLOW_PERIOD = 30


class SMAStrategy(BacktestStrategy):
    """SMA 双均线交叉回测策略。"""

    name = "sma_cross"
    description = "SMA 双均线交叉策略:短期均线上穿长期均线买入,下穿卖出(趋势跟随)"
    category = "trend"
    config_schema: dict[str, Any] = {
        "type": "object",
        "title": "SMA 交叉策略参数",
        "properties": {
            "fast_period": {
                "type": "integer",
                "title": "短期均线周期",
                "default": _DEFAULT_FAST_PERIOD,
                "minimum": 2,
                "maximum": 200,
            },
            "slow_period": {
                "type": "integer",
                "title": "长期均线周期",
                "default": _DEFAULT_SLOW_PERIOD,
                "minimum": 5,
                "maximum": 400,
            },
        },
    }

    def generate_signals(
        self, closes: list[float], params: dict[str, Any]
    ) -> tuple[list[bool], list[bool]]:
        fast_period = int(params.get("fast_period", _DEFAULT_FAST_PERIOD))
        slow_period = int(params.get("slow_period", _DEFAULT_SLOW_PERIOD))
        if fast_period >= slow_period:
            # 短期周期应小于长期,否则交换避免无意义信号
            fast_period, slow_period = min(fast_period, slow_period), max(fast_period, slow_period)

        fast_sma = self.compute_sma(closes, period=fast_period)
        slow_sma = self.compute_sma(closes, period=slow_period)

        entries = [False] * len(closes)
        exits = [False] * len(closes)
        for i in range(1, len(closes)):
            prev_fast = fast_sma[i - 1]
            prev_slow = slow_sma[i - 1]
            cur_fast = fast_sma[i]
            cur_slow = slow_sma[i]
            # 需要 i-1 和 i 两根 K 线的 SMA 均有效才能判断交叉
            if None in (prev_fast, prev_slow, cur_fast, cur_slow):
                continue
            # 金叉:短期从下方穿越到上方
            if prev_fast <= prev_slow and cur_fast > cur_slow:  # type: ignore[operator]
                entries[i] = True
            # 死叉:短期从上方穿越到下方
            elif prev_fast >= prev_slow and cur_fast < cur_slow:  # type: ignore[operator]
                exits[i] = True
        return entries, exits


__all__ = ["SMAStrategy"]
