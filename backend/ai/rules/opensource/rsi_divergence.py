"""RSI 顶底背离策略 —— J. Welles Wilder 经典动量反转策略。

来源:J. Welles Wilder Jr. 1978 年提出 RSI 指标,顶底背离是经典反转信号,
广泛见于 TradingView 社区脚本与 freqtrade 策略集。

策略逻辑:
- 计算 N 周期 RSI(默认 14);
- 顶背离:价格创新高,但 RSI 未创新高(动量衰竭)→ 看跌反转,卖出平仓;
- 底背离:价格创新低,但 RSI 未创新低(下跌动能衰竭)→ 看涨反转,买入开多;
- 回看窗口(默认 20 根)内识别最近两个峰/谷;
- 配合 ATR 止损控制风险。

特点:
- 反转策略,适合震荡行情与趋势末端;
- 信号较少(需要明确的峰/谷结构),但准确率较高;
- 与趋势策略互补,可对冲趋势策略在反转点的亏损。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from plugins.base import PluginMetadata, PluginType


class RSIDivergenceStrategy(BaseStrategy):
    """RSI 顶底背离策略。"""

    metadata = PluginMetadata(
        name="rsi_divergence",
        version="0.1.0",
        type=PluginType.strategy,
        description=(
            "RSI 顶底背离:价格创新高 / 新低但 RSI 未同步,"
            "动量衰竭反转信号,底背离买入、顶背离平仓"
        ),
        author="opensource",
        dependencies=[],
        display_name="RSI 顶底背离",
        display_name_en="RSI Divergence",
        category="动量",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "title": "目标交易对",
                    "description": "如 BTC/USDT",
                },
                "rsi_period": {
                    "type": "integer",
                    "title": "RSI 周期",
                    "minimum": 2,
                    "default": 14,
                    "description": "RSI 计算周期(经典 14)",
                },
                "lookback": {
                    "type": "integer",
                    "title": "峰谷回看窗口",
                    "minimum": 10,
                    "default": 30,
                    "description": "在最近 N 根 K 线内识别峰 / 谷",
                },
                "oversold": {
                    "type": "number",
                    "title": "超卖阈值",
                    "minimum": 0,
                    "maximum": 50,
                    "default": 30.0,
                    "description": "RSI 低于此值视为超卖(底背离在此区间更可靠)",
                },
                "overbought": {
                    "type": "number",
                    "title": "超买阈值",
                    "minimum": 50,
                    "maximum": 100,
                    "default": 70.0,
                    "description": "RSI 高于此值视为超买(顶背离在此区间更可靠)",
                },
                "timeframe": {
                    "type": "string",
                    "title": "K 线周期",
                    "default": "4h",
                    "description": "如 1h / 4h / 1d(背离需要充足时间形成)",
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
                    "description": "动态止损 ATR 周期",
                },
                "atr_stop_multiple": {
                    "type": "number",
                    "title": "ATR 止损倍数",
                    "minimum": 0,
                    "default": 2.0,
                    "description": "止损 = 入场价 - 倍数 * ATR",
                },
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._rsi_period: int = 14
        self._lookback: int = 30
        self._oversold: float = 30.0
        self._overbought: float = 70.0
        self._timeframe: str = "4h"
        self._amount: float = 0.0
        self._atr_period: int = 14
        self._atr_stop_multiple: float = 2.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._rsi_period = int(config.get("rsi_period", 14))
        self._lookback = max(10, int(config.get("lookback", 30)))
        self._oversold = float(config.get("oversold", 30.0))
        self._overbought = float(config.get("overbought", 70.0))
        self._timeframe = config.get("timeframe", "4h")
        self._amount = float(config.get("amount", 0.0))
        self._atr_period = int(config.get("atr_period", 14))
        self._atr_stop_multiple = float(config.get("atr_stop_multiple", 2.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    def _compute_rsi_series(self, closes: list[float]) -> list[float | None]:
        """计算 RSI 序列(与基类 rsi 一致 Wilder 平滑,返回与输入等长序列)。"""
        n = len(closes)
        out: list[float | None] = [None] * n
        period = self._rsi_period
        if period <= 0 or n < period + 1:
            return out
        gains = 0.0
        losses = 0.0
        for i in range(1, period + 1):
            change = closes[i] - closes[i - 1]
            if change >= 0:
                gains += change
            else:
                losses -= change
        avg_gain = gains / period
        avg_loss = losses / period
        if avg_loss == 0:
            out[period] = 100.0
        else:
            rs = avg_gain / avg_loss
            out[period] = 100.0 - (100.0 / (1.0 + rs))
        for i in range(period + 1, n):
            change = closes[i] - closes[i - 1]
            gain = change if change >= 0 else 0.0
            loss = -change if change < 0 else 0.0
            avg_gain = (avg_gain * (period - 1) + gain) / period
            avg_loss = (avg_loss * (period - 1) + loss) / period
            if avg_loss == 0:
                out[i] = 100.0
            else:
                rs = avg_gain / avg_loss
                out[i] = 100.0 - (100.0 / (1.0 + rs))
        return out

    def _find_pivots(
        self, values: list[float | None], pivot_window: int = 3
    ) -> list[tuple[int, float]]:
        """识别局部峰/谷(简化:左右各 pivot_window 根内极值)。"""
        pivots: list[tuple[int, float]] = []
        n = len(values)
        for i in range(pivot_window, n - pivot_window):
            v = values[i]
            if v is None:
                continue
            left = values[i - pivot_window : i]
            right = values[i + 1 : i + 1 + pivot_window]
            if any(x is None for x in left) or any(x is None for x in right):
                continue
            is_high = all(v >= x for x in left + right)  # type: ignore[operator]
            is_low = all(v <= x for x in left + right)  # type: ignore[operator]
            if is_high or is_low:
                pivots.append((i, float(v)))
        return pivots

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # RSI 需 rsi_period + 1 根,加 lookback 用于峰谷识别
        min_len = self._rsi_period + self._lookback + 2
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        closes = self.closes_from_klines(klines)
        rsi_series = self._compute_rsi_series(closes)

        # 取最近 lookback 根的有效 RSI 段(排除未完结的最后一根)
        # 用倒数第二根作为"当前"已完结 K 线
        end_idx = len(closes) - 2
        start_idx = max(self._rsi_period + 1, end_idx - self._lookback)
        window_rsi = rsi_series[start_idx : end_idx + 1]
        window_closes = closes[start_idx : end_idx + 1]
        if len(window_rsi) < 10 or window_rsi[-1] is None:
            return self.hold_signal(self._symbol, "RSI 窗口数据不足")

        # 识别峰谷(简化版:左右各 3 根比较)
        pivots = self._find_pivots(window_rsi, pivot_window=3)
        if len(pivots) < 2:
            return self.hold_signal(self._symbol, "未识别到足够峰谷结构")

        # 取最后两个峰/谷(都为峰 → 判顶背离;都为谷 → 判底背离)
        last_pivots = pivots[-2:]
        # 判断这两个 pivot 是否同类型(都是峰或都是谷)
        # 简化:用值比较相邻 pivot
        idx1, val1 = last_pivots[0]
        idx2, val2 = last_pivots[1]

        # 对应价格
        price1 = window_closes[idx1]
        price2 = window_closes[idx2]

        # 是否为峰类型(局部最大)还是谷类型(局部最小)
        # 用窗口内左右比较判断
        def _is_peak(idx: int) -> bool:
            if idx <= 0 or idx >= len(window_rsi) - 1:
                return False
            left = window_rsi[idx - 1]
            right = window_rsi[idx + 1]
            cur = window_rsi[idx]
            if left is None or right is None or cur is None:
                return False
            return cur >= left and cur >= right

        peak1 = _is_peak(idx1)
        peak2 = _is_peak(idx2)

        price = self._get_last_price(market_data, self._symbol) or closes[-1]
        pos = self._get_position(positions, self._symbol)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        # ATR 止损
        highs = [float(k[2]) for k in klines if len(k) >= 4]
        lows = [float(k[3]) for k in klines if len(k) >= 4]
        atr_val = self.atr(highs, lows, closes, self._atr_period)
        stop_loss = None
        if atr_val is not None and atr_val > 0:
            stop_loss = price - self._atr_stop_multiple * atr_val

        # 底背离:两个谷,price2 < price1(价格新低)且 val2 > val1(RSI 未新低)
        # 且当前 RSI 在超卖区附近(更可靠)
        bearish_div = False
        bullish_div = False
        if peak1 and peak2:
            # 顶背离:price2 > price1(价格新高)且 val2 < val1(RSI 未新高)
            if price2 > price1 and val2 < val1:
                bearish_div = True
        elif not peak1 and not peak2:
            # 底背离:price2 < price1(价格新低)且 val2 > val1(RSI 未新低)
            if price2 < price1 and val2 > val1:
                bullish_div = True

        rsi_now = window_rsi[-1]
        rsi_now_val = rsi_now if rsi_now is not None else 50.0

        # 底背离买入:且当前 RSI 在超卖区或回升中
        if bullish_div and not has_long and rsi_now_val < 50:
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                stop_loss=stop_loss,
                confidence=0.65,
                reason=(
                    f"RSI 底背离: 价格 {price1:.4f}→{price2:.4f}(新低),"
                    f" RSI {val1:.2f}→{val2:.2f}(未新低),当前 RSI={rsi_now_val:.2f}"
                ),
                extra={
                    "divergence": "bullish",
                    "price_pivot1": price1,
                    "price_pivot2": price2,
                    "rsi_pivot1": val1,
                    "rsi_pivot2": val2,
                    "rsi_now": rsi_now_val,
                },
            )
        # 顶背离卖出:且当前 RSI 在超买区或回落中
        if bearish_div and has_long and rsi_now_val > 50:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.65,
                reason=(
                    f"RSI 顶背离: 价格 {price1:.4f}→{price2:.4f}(新高),"
                    f" RSI {val1:.2f}→{val2:.2f}(未新高),平仓"
                ),
                extra={
                    "divergence": "bearish",
                    "price_pivot1": price1,
                    "price_pivot2": price2,
                    "rsi_pivot1": val1,
                    "rsi_pivot2": val2,
                    "rsi_now": rsi_now_val,
                },
            )
        return self.hold_signal(
            self._symbol,
            f"无背离信号: RSI={rsi_now_val:.2f}, 最近 2 个 pivot={len(pivots)}",
        )


__all__ = ["RSIDivergenceStrategy"]
