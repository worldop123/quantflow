"""海龟策略(唐奇安通道突破 + ATR 仓位 sizing)。

经典海龟交易系统的简化实现:
- 入场:价格突破 entry_window(默认 20)日最高价 -> 买入;
- 出场:价格跌破 exit_window(默认 10)日最低价 -> 卖出平仓;
- 仓位 sizing:基于 ATR 的波动率倒数法,风险敞口 = risk_per_trade,
  单位数量 = risk_per_trade / (atr_stop_multiple * ATR);ATR 缺失时回退到固定 amount;
- 止损:入场价 - atr_stop_multiple * ATR。

实现要点:
- 通道基于截至上一根收盘的 K 线计算(排除未完结的当前 K 线);
- ATR 采用 Wilder 平滑(基类 ``atr`` 静态方法);
- risk_per_trade <= 0 时使用配置 amount,不做 ATR sizing。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType


class TurtleStrategy(BaseStrategy):
    """海龟策略:唐奇安通道突破 + ATR 仓位 sizing。"""

    metadata = PluginMetadata(
        name="turtle",
        version="0.1.0",
        type=PluginType.strategy,
        description="海龟策略:20 日高点突破买入、10 日低点跌破卖出,ATR 仓位 sizing",
        author="cc",
        dependencies=[],
        display_name="海龟策略",
        display_name_en="Turtle",
        category="海龟",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "title": "目标交易对", "description": "如 BTC/USDT"},
                "exchange": {"type": "string", "title": "目标交易所", "description": "如 binance / okx / bybit"},
                "entry_window": {"type": "integer", "title": "入场窗口", "minimum": 5, "default": 20, "description": "突破 N 日最高价入场"},
                "exit_window": {"type": "integer", "title": "出场窗口", "minimum": 3, "default": 10, "description": "跌破 N 日最低价出场"},
                "atr_period": {"type": "integer", "title": "ATR 周期", "minimum": 5, "default": 20, "description": "平均真实波幅周期"},
                "atr_stop_multiple": {"type": "number", "title": "ATR 止损倍数", "minimum": 0, "default": 2.0, "description": "止损 = 入场价 - 倍数 * ATR"},
                "risk_per_trade": {
                    "type": "number",
                    "title": "单次风险敞口",
                    "minimum": 0,
                    "default": 0,
                    "description": "计价币种;>0 时启用 ATR sizing",
                },
                "timeframe": {"type": "string", "title": "K 线周期", "default": "1h", "description": "如 15m / 1h / 4h"},
                "amount": {
                    "type": "number",
                    "title": "固定开仓数量",
                    "minimum": 0,
                    "description": "ATR sizing 关闭时使用",
                },
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._exchange: str = ""
        self._entry_window: int = 20
        self._exit_window: int = 10
        self._atr_period: int = 20
        self._atr_stop_multiple: float = 2.0
        self._risk_per_trade: float = 0.0
        self._timeframe: str = settings.default_analysis_timeframe
        self._amount: float = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._exchange = config.get("exchange", "")
        entry_window = int(config.get("entry_window", 20))
        if entry_window < 5:
            entry_window = 20
        exit_window = int(config.get("exit_window", 10))
        if exit_window < 3:
            exit_window = 10
        self._entry_window = entry_window
        self._exit_window = exit_window
        atr_period = int(config.get("atr_period", 20))
        if atr_period < 5:
            atr_period = 20
        self._atr_period = atr_period
        self._atr_stop_multiple = float(config.get("atr_stop_multiple", 2.0))
        self._risk_per_trade = float(config.get("risk_per_trade", 0.0))
        self._timeframe = config.get("timeframe", settings.default_analysis_timeframe)
        self._amount = float(config.get("amount", 0.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # 通道 + ATR 所需最小 K 线数:entry_window+1 与 atr_period+1 取较大
        min_len = max(self._entry_window, self._atr_period) + 1
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        # 通道基于截至上一根收盘的 K 线(排除当前未完结 K 线)
        entry_klines = klines[-(self._entry_window + 1) : -1]
        exit_klines = klines[-(self._exit_window + 1) : -1]
        entry_high = max(float(k[2]) for k in entry_klines if len(k) >= 6)
        exit_low = min(float(k[3]) for k in exit_klines if len(k) >= 6)

        # ATR(全量 K 线,基类方法内部按 Wilder 平滑)
        highs = [float(k[2]) for k in klines if len(k) >= 6]
        lows = [float(k[3]) for k in klines if len(k) >= 6]
        closes = self.closes_from_klines(klines)
        atr_val = self.atr(highs, lows, closes, self._atr_period)

        price = self._get_last_price(market_data, self._symbol) or closes[-1]

        pos = self._get_position(positions, self._symbol, self._exchange or None)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        # 出场信号优先:价格跌破 exit_window 低点 -> 平仓
        if price < exit_low and has_long:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.6,
                reason=f"价格 {price} 跌破 {self._exit_window} 日低点 {exit_low:.4f},平仓",
                extra={
                    "entry_high": entry_high,
                    "exit_low": exit_low,
                    "atr": atr_val,
                    "price": price,
                },
            )

        # 入场信号:价格突破 entry_window 高点
        if price > entry_high and not has_long:
            # ATR 仓位 sizing:risk / (atr_stop_multiple * ATR)
            amount = self._amount
            stop_loss = None
            if atr_val is not None and atr_val > 0:
                stop_loss = price - self._atr_stop_multiple * atr_val
                if self._risk_per_trade > 0:
                    unit_risk = self._atr_stop_multiple * atr_val
                    amount = self._risk_per_trade / unit_risk if unit_risk > 0 else self._amount
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=amount,
                price=None,
                stop_loss=stop_loss,
                confidence=0.65,
                reason=f"价格 {price} 突破 {self._entry_window} 日高点 {entry_high:.4f},入场"
                + (f"(ATR sizing: {amount:.6f})" if self._risk_per_trade > 0 else ""),
                extra={
                    "entry_high": entry_high,
                    "exit_low": exit_low,
                    "atr": atr_val,
                    "stop_loss": stop_loss,
                    "risk_per_trade": self._risk_per_trade,
                    "price": price,
                },
            )
        return self.hold_signal(
            self._symbol,
            f"价格 {price} 位于通道内(entry_high={entry_high:.4f}, exit_low={exit_low:.4f})",
        )


__all__ = ["TurtleStrategy"]
