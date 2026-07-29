"""布林带挤压突破策略 —— John Bollinger 经典波动率压缩突破。

来源:John Bollinger 提出,TradingView 社区广泛流传的"squeeze breakout"策略。

策略逻辑:
- 计算布林带中轨(SMA 20)、上下轨(±2 标准差);
- 带宽(bb_width)=(上轨 - 下轨)/ 中轨,衡量波动率;
- 当带宽收窄至近 N 根 K 线最低水平(挤压),积蓄能量;
- 挤压结束后价格突破上轨 → 买入开多;
- 价格跌破中轨或下轨 → 卖出平仓。

特点:
- 挤压期(低波动)→ 释放期(高波动)的循环是市场基本规律;
- 比单纯突破上下轨更可靠,过滤了宽波动期的假信号;
- 适合 1h / 4h 等中等周期。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType


class BollingerSqueezeStrategy(BaseStrategy):
    """布林带挤压突破策略。"""

    metadata = PluginMetadata(
        name="bollinger_squeeze",
        version="0.1.0",
        type=PluginType.strategy,
        description=(
            "布林带挤压突破:带宽收窄至近期最低后,价格突破上轨买入、"
            "跌破中轨平仓,捕捉波动率扩张"
        ),
        author="opensource",
        dependencies=[],
        display_name="布林带挤压突破",
        display_name_en="Bollinger Squeeze Breakout",
        category="突破",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "title": "目标交易对",
                    "description": "如 BTC/USDT",
                },
                "period": {
                    "type": "integer",
                    "title": "布林带周期",
                    "minimum": 5,
                    "default": 20,
                    "description": "中轨 SMA 周期(经典 20)",
                },
                "num_std": {
                    "type": "number",
                    "title": "标准差倍数",
                    "minimum": 0.5,
                    "default": 2.0,
                    "description": "上下轨 = 中轨 ± N * 标准差",
                },
                "lookback": {
                    "type": "integer",
                    "title": "挤压回看周期",
                    "minimum": 5,
                    "default": 50,
                    "description": "判断带宽是否为近 N 根最低",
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
        self._period: int = 20
        self._num_std: float = 2.0
        self._lookback: int = 50
        self._timeframe: str = settings.default_analysis_timeframe
        self._amount: float = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        period = int(config.get("period", 20))
        self._period = max(5, period)
        self._num_std = float(config.get("num_std", 2.0))
        self._lookback = max(5, int(config.get("lookback", 50)))
        self._timeframe = config.get("timeframe", settings.default_analysis_timeframe)
        self._amount = float(config.get("amount", 0.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # 需要 period + lookback 根才能判断挤压
        min_len = self._period + self._lookback + 2
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        upper, middle, lower = self.BOLL(
            klines, period=self._period, std_dev=self._num_std
        )
        if upper is None or middle is None or lower is None:
            return self.hold_signal(self._symbol, "布林带计算失败")

        # 计算带宽序列 = (upper - lower) / middle
        # 只取有效段(前 period-1 个为 None)
        n = len(upper)
        widths: list[float] = []
        for i in range(n):
            u = upper[i]
            m = middle[i]
            l = lower[i]
            if u is None or m is None or l is None or m == 0:
                continue
            widths.append((u - l) / m)
        if len(widths) < self._lookback:
            return self.hold_signal(self._symbol, "带宽序列不足")

        # 倒数第二根为已完结的最新数据(排除未完结的最后一根)
        width_now = widths[-2]
        # 判断挤压:最近 lookback 根内 bandwidth 是否处于最低 10%(挤压状态)
        recent_widths = widths[-(self._lookback + 1) : -1]  # 不含最后一根
        if len(recent_widths) < self._lookback:
            return self.hold_signal(self._symbol, "回看数据不足")
        sorted_widths = sorted(recent_widths)
        squeeze_threshold_idx = max(1, int(self._lookback * 0.1))
        squeeze_threshold = sorted_widths[squeeze_threshold_idx]
        is_squeezed = width_now <= squeeze_threshold

        # 当前布林带值(已完结最新根)
        i_now = n - 2
        upper_now = upper[i_now]
        middle_now = middle[i_now]
        lower_now = lower[i_now]
        if upper_now is None or middle_now is None or lower_now is None:
            return self.hold_signal(self._symbol, "布林带当前值为 None")

        price = self._get_last_price(market_data, self._symbol)
        if price is None:
            closes = self.closes_from_klines(klines)
            price = closes[-1] if closes else 0.0

        pos = self._get_position(positions, self._symbol)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        # 买入条件:此前处于挤压状态(带宽低) + 当前价格突破上轨
        # 用倒数第三根判定挤压状态(确保已完结),倒数第二根判定突破
        prev_width_is_squeezed = (
            len(widths) >= 3 and widths[-3] <= squeeze_threshold
        )
        breakout_up = price > upper_now and prev_width_is_squeezed

        # 卖出条件:价格跌破中轨(动量衰竭)或跌破下轨(止损)
        breakdown_mid = price < middle_now
        breakdown_low = price < lower_now

        if breakout_up and not has_long:
            # 止损放在中轨下方(突破失败快速离场)
            stop_loss = middle_now
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                stop_loss=stop_loss,
                confidence=0.7,
                reason=(
                    f"布林带挤压后突破上轨: price={price:.4f} > upper={upper_now:.4f},"
                    f" 带宽={width_now:.4f} (挤压阈值={squeeze_threshold:.4f})"
                ),
                extra={
                    "upper": upper_now,
                    "middle": middle_now,
                    "lower": lower_now,
                    "width": width_now,
                    "squeeze_threshold": squeeze_threshold,
                    "is_squeezed": is_squeezed,
                },
            )
        if has_long and (breakdown_mid or breakdown_low):
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            reason = (
                f"价格跌破下轨止损: price={price:.4f} < lower={lower_now:.4f}"
                if breakdown_low
                else f"价格跌破中轨平仓: price={price:.4f} < mid={middle_now:.4f}"
            )
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.6 if breakdown_low else 0.55,
                reason=reason,
                extra={
                    "upper": upper_now,
                    "middle": middle_now,
                    "lower": lower_now,
                    "width": width_now,
                    "exit_reason": "stop_loss" if breakdown_low else "mid_cross",
                },
            )
        return self.hold_signal(
            self._symbol,
            (
                f"无信号: price={price:.4f} "
                f"band=[{lower_now:.4f}, {middle_now:.4f}, {upper_now:.4f}] "
                f"width={width_now:.4f} squeezed={is_squeezed}"
            ),
        )


__all__ = ["BollingerSqueezeStrategy"]
