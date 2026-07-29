"""Supertrend 趋势跟踪策略 —— ATR 波动率自适应趋势线。

来源:Oliver Seban 提出,TradingView 社区广泛流传(PineScript 实现超 10k star)。

策略逻辑:
- 中轨 = (high + low) / 2;
- 基础上轨 = 中轨 + multiplier * ATR(period);
- 基础下轨 = 中轨 - multiplier * ATR(period);
- 趋势线(最终上/下轨)带粘性:
  - 上涨趋势:下轨 = max(基础下轨, 上一根下轨),价格收在下轨之上;
  - 下跌趋势:上轨 = min(基础上轨, 上一根上轨),价格收在上轨之下;
- 价格上穿下跌趋势线(上轨) → 翻多买入;
- 价格下穿上涨趋势线(下轨) → 翻空平仓。

特点:
- ATR 自适应:波动大时趋势线远离价格(避免假突破),波动小时贴近(灵敏跟涨);
- 趋势线粘性:避免普通 ATR 通道的频繁翻转,信号更稳定;
- 适合趋势行情,震荡市会有一定假信号(可配合 ADX 过滤)。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType


class SupertrendStrategy(BaseStrategy):
    """Supertrend ATR 自适应趋势跟踪策略。"""

    metadata = PluginMetadata(
        name="supertrend",
        version="0.1.0",
        type=PluginType.strategy,
        description=(
            "Supertrend 趋势线:ATR 自适应上下轨,价格穿越翻多 / 翻空,"
            "波动率自适应,适合趋势行情"
        ),
        author="opensource",
        dependencies=[],
        display_name="Supertrend 趋势线",
        display_name_en="Supertrend",
        category="趋势",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "title": "目标交易对",
                    "description": "如 BTC/USDT",
                },
                "atr_period": {
                    "type": "integer",
                    "title": "ATR 周期",
                    "minimum": 1,
                    "default": 10,
                    "description": "ATR 计算周期(经典 10)",
                },
                "multiplier": {
                    "type": "number",
                    "title": "ATR 倍数",
                    "minimum": 0.5,
                    "default": 3.0,
                    "description": "趋势线 = 中轨 ± 倍数 * ATR(经典 3.0)",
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
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._atr_period: int = 10
        self._multiplier: float = 3.0
        self._timeframe: str = settings.default_analysis_timeframe
        self._amount: float = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._atr_period = int(config.get("atr_period", 10))
        self._multiplier = float(config.get("multiplier", 3.0))
        self._timeframe = config.get("timeframe", settings.default_analysis_timeframe)
        self._amount = float(config.get("amount", 0.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # ATR 需要 atr_period + 1 根,趋势线粘性需要多根,实际至少 atr_period + 5
        min_len = self._atr_period + 5
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        opens, highs, lows, closes, _ = self._extract_ohlcv(klines)
        n = len(closes)
        if n < self._atr_period + 2:
            return self.hold_signal(self._symbol, "ATR 计算数据不足")

        # 计算 TR 序列(从索引 1 开始)
        trs: list[float] = [0.0]  # trs[0] 无定义,占位
        for i in range(1, n):
            tr = max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
            trs.append(tr)

        # Wilder ATR 序列(从索引 atr_period 开始有值)
        atr_series: list[float | None] = [None] * n
        if len(trs) > self._atr_period:
            atr_val = sum(trs[1 : self._atr_period + 1]) / self._atr_period
            atr_series[self._atr_period] = atr_val
            for i in range(self._atr_period + 1, n):
                atr_val = (atr_val * (self._atr_period - 1) + trs[i]) / self._atr_period
                atr_series[i] = atr_val

        # Supertrend 计算(粘性上下轨 + 趋势方向)
        # upper_basic[i] / lower_basic[i]:基础上下轨
        # final_upper / final_lower:带粘性的最终上下轨
        # trend[i]:1=上涨趋势(价格在 final_lower 之上),-1=下跌趋势
        final_upper: list[float] = [0.0] * n
        final_lower: list[float] = [0.0] * n
        trend: list[int] = [0] * n

        for i in range(self._atr_period, n):
            atr_v = atr_series[i]
            if atr_v is None:
                continue
            mid = (highs[i] + lows[i]) / 2.0
            upper_basic = mid + self._multiplier * atr_v
            lower_basic = mid - self._multiplier * atr_v

            if i == self._atr_period:
                # 种子:趋势由 close 与初始上下轨关系决定
                final_upper[i] = upper_basic
                final_lower[i] = lower_basic
                trend[i] = 1 if closes[i] > final_lower[i] else -1
                continue

            # 粘性:上涨趋势下轨只上不下,下跌趋势上轨只下不上
            # 下轨:若前趋势为上涨(价格在前下轨之上),下轨取 max(基础下轨, 前下轨)
            prev_lower = final_lower[i - 1]
            prev_upper = final_upper[i - 1]
            # lower_basic > prev_lower 或 prev close > prev_lower → 上抬下轨
            if lower_basic > prev_lower or closes[i - 1] < prev_lower:
                final_lower[i] = lower_basic
            else:
                final_lower[i] = prev_lower

            if upper_basic < prev_upper or closes[i - 1] > prev_upper:
                final_upper[i] = upper_basic
            else:
                final_upper[i] = prev_upper

            # 趋势翻转判定
            if trend[i - 1] == 1 and closes[i] < final_lower[i]:
                trend[i] = -1
            elif trend[i - 1] == -1 and closes[i] > final_upper[i]:
                trend[i] = 1
            else:
                trend[i] = trend[i - 1]

        # 取最后两根已完结 K 线(倒数第三与倒数第二,排除未完结的最后一根)
        if n < 3:
            return self.hold_signal(self._symbol, "趋势线计算数据不足")
        i_now = n - 2
        i_prev = n - 3
        if i_now < self._atr_period or i_prev < self._atr_period:
            return self.hold_signal(self._symbol, "ATR 预热期未结束")

        trend_now = trend[i_now]
        trend_prev = trend[i_prev]

        pos = self._get_position(positions, self._symbol)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        # 翻多:前根为下跌趋势,当前根转为上涨趋势
        bull_flip = trend_prev == -1 and trend_now == 1
        # 翻空:前根为上涨趋势,当前根转为下跌趋势
        bear_flip = trend_prev == 1 and trend_now == -1

        # 止损用当前下轨(上涨趋势下)
        stop_loss = (
            final_lower[i_now] if trend_now == 1 and final_lower[i_now] > 0 else None
        )

        if bull_flip and not has_long:
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                stop_loss=stop_loss,
                confidence=0.7,
                reason=(
                    f"Supertrend 翻多: trend {trend_prev}→{trend_now},"
                    f" 下轨={final_lower[i_now]:.4f}"
                ),
                extra={
                    "trend": trend_now,
                    "lower_band": final_lower[i_now],
                    "upper_band": final_upper[i_now],
                    "atr": atr_series[i_now],
                },
            )
        if bear_flip and has_long:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.7,
                reason=(
                    f"Supertrend 翻空: trend {trend_prev}→{trend_now},"
                    f" 上轨={final_upper[i_now]:.4f},平仓"
                ),
                extra={
                    "trend": trend_now,
                    "lower_band": final_lower[i_now],
                    "upper_band": final_upper[i_now],
                    "atr": atr_series[i_now],
                },
            )
        return self.hold_signal(
            self._symbol,
            f"无趋势翻转: trend={trend_now}",
        )


__all__ = ["SupertrendStrategy"]
