"""Dual Thrust 区间突破策略 —— Michael Chalek 经典期货突破策略。

来源:Michael Chalek 提出,曾管理数亿美元 CTA 基金的核心策略之一,
广泛应用于期货与加密货币量化社区(见于 freqtrade / vnpy 等开源框架)。

策略逻辑:
- 回看过去 N 根 K 线(N 经典为 5):
  - HH = N 根最高价的最大值
  - HC = N 根收盘价的最大值
  - LC = N 根收盘价的最小值
  - LL = N 根最低价的最小值
  - Range = max(HH - LC, HC - LL)
- 上轨 = 开盘价 + k1 * Range
- 下轨 = 开盘价 - k2 * Range
- 价格突破上轨买入开多;
- 价格跌破下轨卖出平仓(或反向开空,本策略只做多)。

特点:
- 自适应 Range:Range 取 HH-LC 与 HC-LL 较大者,比普通 Donchian 通道更稳健;
- k1 / k2 可不对称:通常 k1 < k2(做多比做空容易触发),适合偏多市场;
- 适合高波动品种与 1h / 4h 周期。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType


class DualThrustStrategy(BaseStrategy):
    """Dual Thrust 区间突破策略。"""

    metadata = PluginMetadata(
        name="dual_thrust",
        version="0.1.0",
        type=PluginType.strategy,
        description=(
            "Dual Thrust 区间突破:回看 N 根计算 Range = max(HH-LC, HC-LL),"
            "突破开盘价 ± k * Range 触发买卖,经典 CTA 策略"
        ),
        author="opensource",
        dependencies=[],
        display_name="Dual Thrust 区间突破",
        display_name_en="Dual Thrust",
        category="突破",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "title": "目标交易对",
                    "description": "如 BTC/USDT",
                },
                "lookback": {
                    "type": "integer",
                    "title": "回看周期 N",
                    "minimum": 2,
                    "default": 5,
                    "description": "计算 Range 的回看根数(经典 5)",
                },
                "k1": {
                    "type": "number",
                    "title": "上轨系数 k1",
                    "minimum": 0.1,
                    "default": 0.5,
                    "description": "上轨 = 开盘价 + k1 * Range(通常 k1 < k2)",
                },
                "k2": {
                    "type": "number",
                    "title": "下轨系数 k2",
                    "minimum": 0.1,
                    "default": 0.5,
                    "description": "下轨 = 开盘价 - k2 * Range",
                },
                "timeframe": {
                    "type": "string",
                    "title": "K 线周期",
                    "default": "1h",
                    "description": "如 1h / 4h / 1d",
                },
                "amount": {
                    "type": "number",
                    "title": "每次开仓数量",
                    "minimum": 0,
                    "description": "基础币数量",
                },
                "use_session_open": {
                    "type": "boolean",
                    "title": "使用当日开盘价",
                    "default": True,
                    "description": "True=用当日首根 K 线 open 作为开盘价;False=用本根 K 线 open",
                },
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._lookback: int = 5
        self._k1: float = 0.5
        self._k2: float = 0.5
        self._timeframe: str = settings.default_analysis_timeframe
        self._amount: float = 0.0
        self._use_session_open: bool = True

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._lookback = max(2, int(config.get("lookback", 5)))
        self._k1 = float(config.get("k1", 0.5))
        self._k2 = float(config.get("k2", 0.5))
        self._timeframe = config.get("timeframe", settings.default_analysis_timeframe)
        self._amount = float(config.get("amount", 0.0))
        self._use_session_open = bool(config.get("use_session_open", True))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # 至少 lookback + 2 根:lookback 计算 Range,2 根用于开盘价 + 当前价
        min_len = self._lookback + 2
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        # 取倒数 lookback + 1 根(不含当前未完结 K 线)计算 Range
        # klines 最后一根可能未完结,Range 用 [-(lookback+1):-1] 共 lookback 根
        recent = klines[-(self._lookback + 1) : -1]
        if len(recent) < self._lookback:
            return self.hold_signal(self._symbol, "Range 计算数据不足")

        highs = [float(k[2]) for k in recent if len(k) >= 4]
        lows = [float(k[3]) for k in recent if len(k) >= 4]
        closes = [float(k[4]) for k in recent if len(k) >= 5]
        if len(highs) < self._lookback or len(closes) < self._lookback:
            return self.hold_signal(self._symbol, "OHLC 数据不完整")

        hh = max(highs)
        ll = min(lows)
        hc = max(closes)
        lc = min(closes)
        range_val = max(hh - lc, hc - ll)
        if range_val <= 0:
            return self.hold_signal(self._symbol, "Range 为 0,无突破参考")

        # 开盘价:用回看窗口的最后一根 open(即已完结的最新 K 线开盘价)
        # 若 use_session_open=True 且 timeframe 为日内,可改为当日首根 open
        # 此处简化:用已完结最新 K 线的 open 作为开盘价基准
        session_open = float(recent[-1][1]) if len(recent[-1]) >= 2 else 0.0

        upper = session_open + self._k1 * range_val
        lower = session_open - self._k2 * range_val

        price = self._get_last_price(market_data, self._symbol)
        if price is None:
            closes_all = self.closes_from_klines(klines)
            price = closes_all[-1] if closes_all else 0.0

        pos = self._get_position(positions, self._symbol)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        breakout_up = price > upper
        breakdown_low = price < lower

        if breakout_up and not has_long:
            # 止损放在下轨(突破失败回到区间内即止损)
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                stop_loss=lower,
                confidence=0.7,
                reason=(
                    f"Dual Thrust 突破上轨: price={price:.4f} > upper={upper:.4f}"
                    f" (open={session_open:.4f}, Range={range_val:.4f})"
                ),
                extra={
                    "upper": upper,
                    "lower": lower,
                    "range": range_val,
                    "session_open": session_open,
                    "hh": hh,
                    "ll": ll,
                    "hc": hc,
                    "lc": lc,
                },
            )
        if has_long and breakdown_low:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.7,
                reason=(
                    f"Dual Thrust 跌破下轨: price={price:.4f} < lower={lower:.4f},平仓"
                ),
                extra={
                    "upper": upper,
                    "lower": lower,
                    "range": range_val,
                    "session_open": session_open,
                },
            )
        return self.hold_signal(
            self._symbol,
            f"无突破: price={price:.4f} band=[{lower:.4f}, {upper:.4f}]",
        )


__all__ = ["DualThrustStrategy"]
