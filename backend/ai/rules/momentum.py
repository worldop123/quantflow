"""动量策略(收益率动量)。

计算 N 周期收益率动量,动量超过阈值时买入(强者恒强),低于负阈值时卖出。
适合单边趋势行情,与趋势跟踪的区别在于以收益率变化为信号而非均线交叉。

实现要点:
- 动量 = (当前收盘价 - N 周期前收盘价) / N 周期前收盘价;
- 为避免未完结 K 线抖动,以截至上一根收盘的 K 线计算动量;
- 动量 > threshold 且未持多仓 -> 买入;动量 < -threshold 且持多仓 -> 卖出平仓;
- 其余情形 -> hold。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType


class MomentumStrategy(BaseStrategy):
    """动量策略:收益率动量突破阈值时建仓 / 平仓。"""

    metadata = PluginMetadata(
        name="momentum",
        version="0.1.0",
        type=PluginType.strategy,
        description="动量策略:N 周期收益率动量超阈值买入,强者恒强",
        author="cc",
        dependencies=[],
        display_name="动量策略",
        display_name_en="Momentum",
        category="动量",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "title": "目标交易对", "description": "如 BTC/USDT"},
                "exchange": {"type": "string", "title": "目标交易所", "description": "如 binance / okx / bybit"},
                "window": {"type": "integer", "title": "动量周期", "minimum": 3, "default": 14, "description": "动量计算回看周期"},
                "threshold": {
                    "type": "number",
                    "title": "动量阈值",
                    "minimum": 0,
                    "default": 0.02,
                    "description": "如 0.02 表示 2%;动量 > 阈值买入, < -阈值卖出",
                },
                "timeframe": {"type": "string", "title": "K 线周期", "default": "1h", "description": "如 15m / 1h / 4h"},
                "amount": {"type": "number", "title": "每次开仓数量", "minimum": 0, "description": "基础币数量"},
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._exchange: str = ""
        self._window: int = 14
        self._threshold: float = 0.02
        self._timeframe: str = settings.default_analysis_timeframe
        self._amount: float = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._exchange = config.get("exchange", "")
        window = int(config.get("window", 14))
        if window < 3:
            window = 14
        self._window = window
        self._threshold = float(config.get("threshold", 0.02))
        self._timeframe = config.get("timeframe", settings.default_analysis_timeframe)
        self._amount = float(config.get("amount", 0.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # 需 window+1 根已完结 K 线 + 当前 K 线(共 window+2)
        min_len = self._window + 2
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        closes = self.closes_from_klines(klines)
        # 以截至上一根收盘的 K 线计算动量(排除未完结的当前 K 线)
        closed = closes[:-1]
        current = closed[-1]
        past = closed[-(self._window + 1)]
        if past <= 0:
            return self.hold_signal(self._symbol, "基准价为 0,无法计算动量")
        momentum = (current - past) / past

        price = self._get_last_price(market_data, self._symbol) or closes[-1]

        pos = self._get_position(positions, self._symbol, self._exchange or None)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        if momentum > self._threshold and not has_long:
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                confidence=0.6,
                reason=f"动量 {momentum:.4f} > {self._threshold},买入",
                extra={
                    "momentum": momentum,
                    "threshold": self._threshold,
                    "current": current,
                    "past": past,
                    "price": price,
                },
            )
        if momentum < -self._threshold and has_long:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.6,
                reason=f"动量 {momentum:.4f} < {-self._threshold},平仓",
                extra={
                    "momentum": momentum,
                    "threshold": self._threshold,
                    "current": current,
                    "past": past,
                    "price": price,
                },
            )
        return self.hold_signal(
            self._symbol,
            f"动量 {momentum:.4f} 未达阈值(±{self._threshold})",
        )


__all__ = ["MomentumStrategy"]
