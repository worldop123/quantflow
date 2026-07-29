"""跨所套利策略。

监控同一交易对在两个交易所的价差,当价差超过阈值(扣除估算手续费后)时,
在低价所买入、高价所卖出,锁定无风险套利收益。

实现要点:
- ``exchange_a`` / ``exchange_b`` 为两个目标交易所 id;
- ``min_spread_pct`` 为最小触发价差百分比(应 > 双边手续费率之和);
- ``market_data`` 需包含两个交易所的 ticker(由 TraderEngine 组装,键格式
  ``<exchange>:<symbol>``);
- 仅产出单边信号(先在低价所买入),另一边由上层编排或对冲模块执行;
- 实际套利需考虑提币延迟、资金分布、滑点,此处仅产出信号供决策层评估。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from plugins.base import PluginMetadata, PluginType


class ArbitrageStrategyPlugin(BaseStrategy):
    """跨所套利:价差超过阈值时双边对冲。"""

    metadata = PluginMetadata(
        name="arbitrage_strategy",
        version="0.1.0",
        type=PluginType.strategy,
        description="跨所套利:监控两所价差,超阈值时低买高卖",
        author="cc",
        dependencies=[],
        display_name="跨所套利",
        display_name_en="Arbitrage",
        category="套利",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "title": "目标交易对", "description": "如 BTC/USDT"},
                "exchange_a": {"type": "string", "title": "交易所 A", "description": "低价买入方 id,如 binance"},
                "exchange_b": {"type": "string", "title": "交易所 B", "description": "高价卖出方 id,如 okx"},
                "min_spread_pct": {
                    "type": "number",
                    "title": "最小触发价差(%)",
                    "minimum": 0,
                    "default": 0.5,
                    "description": "价差超过此值才触发(应 > 双边手续费)",
                },
                "amount": {"type": "number", "title": "单次套利数量", "minimum": 0, "description": "基础币数量"},
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._exchange_a: str = ""
        self._exchange_b: str = ""
        self._min_spread_pct: float = 0.5
        self._amount: float = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._exchange_a = config.get("exchange_a", "binance")
        self._exchange_b = config.get("exchange_b", "okx")
        self._min_spread_pct = float(config.get("min_spread_pct", 0.5))
        self._amount = float(config.get("amount", 0.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        price_a = self._get_price(market_data, self._exchange_a, self._symbol)
        price_b = self._get_price(market_data, self._exchange_b, self._symbol)
        if price_a is None or price_b is None:
            return self.hold_signal(
                self._symbol,
                f"缺少行情: {self._exchange_a}={price_a} {self._exchange_b}={price_b}",
            )

        # 计算价差百分比(相对较低价)
        if price_a == 0 or price_b == 0:
            return self.hold_signal(self._symbol, "价格为 0,无法计算价差")
        spread_pct = abs(price_a - price_b) / min(price_a, price_b) * 100.0

        if spread_pct < self._min_spread_pct:
            return self.hold_signal(
                self._symbol,
                f"价差 {spread_pct:.4f}% < 阈值 {self._min_spread_pct}%",
            )

        # 判定买卖方向:在低价所买入,高价所卖出
        if price_a < price_b:
            buy_exchange = self._exchange_a
            sell_exchange = self._exchange_b
            buy_price = price_a
        else:
            buy_exchange = self._exchange_b
            sell_exchange = self._exchange_a
            buy_price = price_b

        # 产出买入信号(低价所),卖出边由上层编排执行(同 symbol 跨所对冲)
        return self._make_signal(
            action="buy",
            symbol=self._symbol,
            side="long",
            amount=self._amount,
            price=None,
            confidence=0.8,
            reason=(
                f"跨所套利:价差 {spread_pct:.4f}% >= {self._min_spread_pct}%;"
                f"买入 {buy_exchange}@{buy_price} 卖出 {sell_exchange}"
            ),
            extra={
                "buy_exchange": buy_exchange,
                "sell_exchange": sell_exchange,
                "buy_price": buy_price,
                "spread_pct": spread_pct,
                "price_a": price_a,
                "price_b": price_b,
            },
        )

    @staticmethod
    def _get_price(
        market_data: dict[str, Any], exchange: str, symbol: str
    ) -> float | None:
        """从 market_data 提取指定交易所 + symbol 的最新价。

        market_data["tickers"] 约定两种键格式:
        - ``<exchange>:<symbol>``(跨所场景,优先);
        - ``<symbol>``(单所场景,回退)。
        """
        tickers = market_data.get("tickers") or {}
        # 优先跨所键
        ticker = tickers.get(f"{exchange}:{symbol}")
        if ticker is None:
            ticker = tickers.get(symbol)
        if not ticker:
            return None
        last = ticker.get("last")
        if last is not None:
            return float(last)
        bid = ticker.get("bid")
        ask = ticker.get("ask")
        if bid is not None and ask is not None:
            return (float(bid) + float(ask)) / 2.0
        return None


__all__ = ["ArbitrageStrategyPlugin"]
