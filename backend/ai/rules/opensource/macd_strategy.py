"""MACD 柱状图交叉策略 —— Gerald Appel (1979) 经典动量策略。

来源:Gerald Appel 1979 年提出,广泛见于 freqtrade / ccxt 社区策略实现。

策略逻辑:
- 计算 MACD 线 = EMA(12) - EMA(26);
- 信号线 = MACD 线的 EMA(9);
- 柱状图 = MACD 线 - 信号线;
- 柱状图由负转正(零轴上穿)买入开多;
- 柱状图由正转负(零轴下穿)卖出平仓;
- 仅在柱状图穿越零轴时发出信号(避免信号线金叉的频繁假信号)。

适用场景:
- 中等波动率、有明确趋势的标的;
- 1h / 4h timeframe 平衡灵敏度与噪声;
- 配合 ATR 止损控制风险。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType


class MACDCrossoverStrategy(BaseStrategy):
    """MACD 柱状图零轴交叉策略。"""

    metadata = PluginMetadata(
        name="macd_crossover",
        version="0.1.0",
        type=PluginType.strategy,
        description=(
            "MACD 柱状图零轴交叉:柱状图由负转正买入、由正转负卖出,"
            "比信号线金叉更稳定,适合中等波动行情"
        ),
        author="opensource",
        dependencies=[],
        display_name="MACD 柱状图交叉",
        display_name_en="MACD Histogram Crossover",
        category="动量",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "title": "目标交易对",
                    "description": "如 BTC/USDT",
                },
                "fast_period": {
                    "type": "integer",
                    "title": "MACD 快线周期",
                    "minimum": 2,
                    "default": 12,
                    "description": "EMA 快线周期(经典 12)",
                },
                "slow_period": {
                    "type": "integer",
                    "title": "MACD 慢线周期",
                    "minimum": 3,
                    "default": 26,
                    "description": "EMA 慢线周期(经典 26)",
                },
                "signal_period": {
                    "type": "integer",
                    "title": "信号线周期",
                    "minimum": 2,
                    "default": 9,
                    "description": "信号线 EMA 周期(经典 9)",
                },
                "timeframe": {
                    "type": "string",
                    "title": "K 线周期",
                    "default": "1h",
                    "description": "如 15m / 1h / 4h",
                },
                "amount": {
                    "type": "number",
                    "title": "每次开仓数量",
                    "minimum": 0,
                    "description": "基础币数量",
                },
                "atr_period": {
                    "type": "integer",
                    "title": "ATR 周期",
                    "minimum": 1,
                    "default": 14,
                    "description": "平均真实波幅周期(动态止损)",
                },
                "atr_stop_multiple": {
                    "type": "number",
                    "title": "ATR 止损倍数",
                    "minimum": 0,
                    "default": 2.5,
                    "description": "止损 = 入场价 - 倍数 * ATR",
                },
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._fast_period: int = 12
        self._slow_period: int = 26
        self._signal_period: int = 9
        self._timeframe: str = settings.default_analysis_timeframe
        self._amount: float = 0.0
        self._atr_period: int = 14
        self._atr_stop_multiple: float = 2.5

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._fast_period = int(config.get("fast_period", 12))
        self._slow_period = int(config.get("slow_period", 26))
        if self._slow_period <= self._fast_period:
            self._slow_period = self._fast_period + 5
        self._signal_period = int(config.get("signal_period", 9))
        self._timeframe = config.get("timeframe", settings.default_analysis_timeframe)
        self._amount = float(config.get("amount", 0.0))
        self._atr_period = int(config.get("atr_period", 14))
        self._atr_stop_multiple = float(config.get("atr_stop_multiple", 2.5))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # MACD 需要 slow_period + signal_period 根 K 线才能稳定输出
        min_len = self._slow_period + self._signal_period + 2
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        # 调用基类 MACD 指标(返回 macd_line / signal_line / histogram 序列)
        macd_line, signal_line, histogram = self.MACD(
            klines, fast=self._fast_period, slow=self._slow_period,
            signal=self._signal_period,
        )

        # 取最近两根的柱状图(倒数第二根为已完结,最后一根为当前)
        # 但 K 线最后一根可能未完结,改用倒数第二与第三根对比避免抖动
        if len(histogram) < 3:
            return self.hold_signal(self._symbol, "MACD 计算数据不足")
        # 倒数第二根(已完结)与倒数第三根(已完结)对比
        hist_now = histogram[-2]
        hist_prev = histogram[-3]
        if hist_now is None or hist_prev is None:
            return self.hold_signal(self._symbol, "MACD 柱状图预热期未结束")

        # 零轴上穿(柱状图由负转正)= 买入信号
        bullish_cross = hist_prev < 0 and hist_now > 0
        # 零轴下穿(柱状图由正转负)= 卖出信号
        bearish_cross = hist_prev > 0 and hist_now < 0

        price = self._get_last_price(market_data, self._symbol)
        if price is None:
            closes = self.closes_from_klines(klines)
            price = closes[-1] if closes else 0.0

        pos = self._get_position(positions, self._symbol)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        # ATR 止损
        highs = [float(k[2]) for k in klines if len(k) >= 4]
        lows = [float(k[3]) for k in klines if len(k) >= 4]
        closes = self.closes_from_klines(klines)
        atr_val = self.atr(highs, lows, closes, self._atr_period)
        stop_loss = None
        if atr_val is not None and atr_val > 0:
            stop_loss = price - self._atr_stop_multiple * atr_val

        if bullish_cross and not has_long:
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                stop_loss=stop_loss,
                confidence=0.65,
                reason=(
                    f"MACD 柱状图零轴上穿: {hist_prev:.4f} → {hist_now:.4f}"
                ),
                extra={
                    "macd": macd_line[-2],
                    "signal": signal_line[-2],
                    "histogram": hist_now,
                    "crossover": "bullish",
                },
            )
        if bearish_cross and has_long:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.65,
                reason=(
                    f"MACD 柱状图零轴下穿: {hist_prev:.4f} → {hist_now:.4f},平仓"
                ),
                extra={
                    "macd": macd_line[-2],
                    "signal": signal_line[-2],
                    "histogram": hist_now,
                    "crossover": "bearish",
                },
            )
        return self.hold_signal(
            self._symbol,
            f"无零轴穿越: hist={hist_now:.4f}",
        )


__all__ = ["MACDCrossoverStrategy"]
