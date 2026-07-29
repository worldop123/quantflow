"""双均线交叉策略(金叉死叉)—— 经典技术分析基础策略。

来源:经典技术分析方法,广泛见于 freqtrade-strategies / TradingView 社区脚本。

策略逻辑:
- 计算快慢两条移动平均线(SMA 或 EMA);
- 金叉(快线上穿慢线)买入开多;
- 死叉(快线下穿慢线)卖出平仓;
- ATR 动态止损(入场价 - N * ATR),避免固定百分比止损的滞后。

与项目内置 ``trend_strategy`` 的区别:
- ``trend_strategy`` 默认 10/30 EMA 周期,偏向中短期;
- 本策略默认 50/200 SMA 周期,对应经典"黄金交叉 / 死亡交叉"长期趋势信号;
- 适用更大 timeframe(默认 1d,可选 4h / 1w),适合长线持仓。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from plugins.base import PluginMetadata, PluginType


class MACrossoverStrategy(BaseStrategy):
    """双均线交叉策略(经典金叉死叉,50/200 SMA 默认)。"""

    metadata = PluginMetadata(
        name="ma_crossover",
        version="0.1.0",
        type=PluginType.strategy,
        description=(
            "双均线交叉(金叉死叉):快线上穿慢线买入、下穿卖出,"
            "默认 50/200 SMA 对应经典黄金交叉 / 死亡交叉信号"
        ),
        author="opensource",
        dependencies=[],
        display_name="双均线交叉(金叉死叉)",
        display_name_en="MA Crossover (Golden/Death Cross)",
        category="趋势",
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
                    "title": "快线周期",
                    "minimum": 2,
                    "default": 50,
                    "description": "快均线周期(经典黄金交叉用 50)",
                },
                "slow_period": {
                    "type": "integer",
                    "title": "慢线周期",
                    "minimum": 3,
                    "default": 200,
                    "description": "慢均线周期(经典黄金交叉用 200)",
                },
                "ma_type": {
                    "type": "string",
                    "title": "均线类型",
                    "enum": ["sma", "ema"],
                    "default": "sma",
                    "description": "sma=简单均线, ema=指数均线",
                },
                "timeframe": {
                    "type": "string",
                    "title": "K 线周期",
                    "default": "1d",
                    "description": "如 4h / 1d / 1w(长线策略推荐日级)",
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
                    "description": "平均真实波幅周期(用于动态止损)",
                },
                "atr_stop_multiple": {
                    "type": "number",
                    "title": "ATR 止损倍数",
                    "minimum": 0,
                    "default": 3.0,
                    "description": "止损 = 入场价 - 倍数 * ATR(长线建议 3 倍)",
                },
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._fast_period: int = 50
        self._slow_period: int = 200
        self._ma_type: str = "sma"
        self._timeframe: str = "1d"
        self._amount: float = 0.0
        self._atr_period: int = 14
        self._atr_stop_multiple: float = 3.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._fast_period = int(config.get("fast_period", 50))
        self._slow_period = int(config.get("slow_period", 200))
        if self._slow_period <= self._fast_period:
            self._slow_period = self._fast_period + 20
        self._ma_type = config.get("ma_type", "sma")
        self._timeframe = config.get("timeframe", "1d")
        self._amount = float(config.get("amount", 0.0))
        self._atr_period = int(config.get("atr_period", 14))
        self._atr_stop_multiple = float(config.get("atr_stop_multiple", 3.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # 需要 slow_period + 2 根:slow_period 用于计算慢线,+2 用于前后两根对比
        min_len = self._slow_period + 2
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        closes = self.closes_from_klines(klines)
        # 基于截至上一根收盘的数据计算(避免未完结 K 线抖动)
        fast_now = self._ma_for(closes[:-1], self._fast_period)
        slow_now = self._ma_for(closes[:-1], self._slow_period)
        fast_prev = self._ma_for(closes[:-2], self._fast_period)
        slow_prev = self._ma_for(closes[:-2], self._slow_period)

        if (
            fast_now is None
            or slow_now is None
            or fast_prev is None
            or slow_prev is None
        ):
            return self.hold_signal(self._symbol, "均线计算数据不足")

        price = self._get_last_price(market_data, self._symbol) or closes[-1]
        golden_cross = fast_prev <= slow_prev and fast_now > slow_now
        death_cross = fast_prev >= slow_prev and fast_now < slow_now

        pos = self._get_position(positions, self._symbol)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        # ATR 动态止损
        highs = [float(k[2]) for k in klines if len(k) >= 4]
        lows = [float(k[3]) for k in klines if len(k) >= 4]
        atr_val = self.atr(highs, lows, closes, self._atr_period)
        stop_loss = None
        if atr_val is not None and atr_val > 0:
            stop_loss = price - self._atr_stop_multiple * atr_val

        if golden_cross and not has_long:
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                stop_loss=stop_loss,
                confidence=0.7,
                reason=(
                    f"金叉: fast({fast_now:.4f}) 上穿 slow({slow_now:.4f})"
                ),
                extra={
                    "fast": fast_now,
                    "slow": slow_now,
                    "atr": atr_val,
                    "crossover": "golden",
                },
            )
        if death_cross and has_long:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.7,
                reason=(
                    f"死叉: fast({fast_now:.4f}) 下穿 slow({slow_now:.4f}),平仓"
                ),
                extra={
                    "fast": fast_now,
                    "slow": slow_now,
                    "atr": atr_val,
                    "crossover": "death",
                },
            )
        return self.hold_signal(
            self._symbol,
            f"无交叉: fast={fast_now:.4f} slow={slow_now:.4f}",
        )

    def _ma_for(self, closes: list[float], period: int) -> float | None:
        """按指定周期与类型计算移动平均。"""
        if self._ma_type == "sma":
            return self.sma(closes, period)
        return self.ema(closes, period)


__all__ = ["MACrossoverStrategy"]
