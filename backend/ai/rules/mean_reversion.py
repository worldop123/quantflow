"""均值回归策略(布林带)。

计算 N 周期均线 + 标准差构造布林带,价格跌破下轨时买入(预期回归均值),
涨破上轨时卖出平仓,回到中轨时持有。适合震荡行情。

实现要点:
- 中轨 = 收盘价 SMA(window),上下轨 = 中轨 ± num_std * 总体标准差;
- 为避免未完结 K 线抖动,布林带基于截至上一根收盘的数据计算;
- 价格跌破下轨且未持多仓 -> 买入开仓;涨破上轨且持多仓 -> 卖出平仓;
- 其余情形 -> hold。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType


class MeanReversionStrategy(BaseStrategy):
    """均值回归策略:布林带下轨买入、上轨卖出。"""

    metadata = PluginMetadata(
        name="mean_reversion",
        version="0.1.0",
        type=PluginType.strategy,
        description="均值回归:布林带下轨买入、上轨卖出,预期价格回归均线",
        author="cc",
        dependencies=[],
        display_name="均值回归",
        display_name_en="Mean Reversion",
        category="均值回归",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "title": "目标交易对", "description": "如 BTC/USDT"},
                "exchange": {"type": "string", "title": "目标交易所", "description": "如 binance / okx / bybit"},
                "window": {"type": "integer", "title": "均线周期", "minimum": 5, "default": 20, "description": "布林带中轨 SMA 周期"},
                "num_std": {"type": "number", "title": "标准差倍数", "minimum": 0.5, "default": 2.0, "description": "上下轨 = 中轨 ± N * 标准差"},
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
        self._window: int = 20
        self._num_std: float = 2.0
        self._timeframe: str = settings.default_analysis_timeframe
        self._amount: float = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._exchange = config.get("exchange", "")
        window = int(config.get("window", 20))
        if window < 5:
            window = 20
        self._window = window
        self._num_std = float(config.get("num_std", 2.0))
        self._timeframe = config.get("timeframe", settings.default_analysis_timeframe)
        self._amount = float(config.get("amount", 0.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # 需 window 根已完结 K 线 + 当前 K 线(共 window+1)
        min_len = self._window + 1
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        closes = self.closes_from_klines(klines)
        # 布林带基于截至上一根收盘的数据(排除未完结的当前 K 线)
        window_closes = closes[-(self._window + 1) : -1]
        if len(window_closes) < self._window:
            return self.hold_signal(self._symbol, "布林带计算数据不足")

        mean = sum(window_closes) / self._window
        variance = sum((x - mean) ** 2 for x in window_closes) / self._window
        std = variance ** 0.5
        upper = mean + self._num_std * std
        lower = mean - self._num_std * std

        price = self._get_last_price(market_data, self._symbol) or closes[-1]

        pos = self._get_position(positions, self._symbol, self._exchange or None)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        if price < lower and not has_long:
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,  # 市价跟进
                confidence=0.65,
                reason=f"价格 {price} 跌破布林下轨 {lower:.4f},均值回归买入",
                extra={
                    "upper": upper,
                    "middle": mean,
                    "lower": lower,
                    "std": std,
                    "price": price,
                },
            )
        if price > upper and has_long:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.65,
                reason=f"价格 {price} 涨破布林上轨 {upper:.4f},平仓",
                extra={
                    "upper": upper,
                    "middle": mean,
                    "lower": lower,
                    "std": std,
                    "price": price,
                },
            )
        return self.hold_signal(
            self._symbol,
            f"价格 {price} 位于布林带内(lower={lower:.4f}, upper={upper:.4f})",
        )


__all__ = ["MeanReversionStrategy"]
