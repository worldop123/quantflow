"""吊灯止损趋势跟踪策略 —— Charles Le Beau 经典 trailing stop 策略。

来源:Charles Le Beau 提出,被 Alexander Elder 在《Come Into My Trading Room》
推广,广泛见于 TradingView 社区与趋势跟踪 CTA 基金。

策略逻辑:
- 计算 ATR(period),默认 22(月线 ≈ 22 个交易日);
- 上涨趋势中:止损线 = 最高价(high) - multiplier * ATR(默认 3 倍);
- 止损线只上不下(trailing,跟随最高价上移,不随回落下移);
- 价格跌破止损线 → 卖出平仓;
- 价格创新高且无持仓 → 买入开多(顺势加仓);
- 适合长线趋势跟踪,典型使用 1d timeframe。

特点:
- ATR 自适应:波动大止损远(避免被洗出),波动小止损近(保护利润);
- Trailing 性质:跟随趋势放大盈利,损失有限;
- 是海龟交易系统与许多 CTA 基金的核心出场逻辑。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from plugins.base import PluginMetadata, PluginType


class ChandelierExitStrategy(BaseStrategy):
    """吊灯止损(Chandelier Exit)趋势跟踪策略。"""

    metadata = PluginMetadata(
        name="chandelier_exit",
        version="0.1.0",
        type=PluginType.strategy,
        description=(
            "吊灯止损趋势跟踪:止损线 = 最高价 - N * ATR,trailing 跟随,"
            "跌破止损平仓,创新高买入,CTA 经典长线策略"
        ),
        author="opensource",
        dependencies=[],
        display_name="吊灯止损趋势跟踪",
        display_name_en="Chandelier Exit",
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
                    "default": 22,
                    "description": "ATR 周期(经典 22,月线)",
                },
                "multiplier": {
                    "type": "number",
                    "title": "ATR 倍数",
                    "minimum": 0.5,
                    "default": 3.0,
                    "description": "止损 = 最高价 - 倍数 * ATR(经典 3.0)",
                },
                "lookback": {
                    "type": "integer",
                    "title": "最高价回看周期",
                    "minimum": 5,
                    "default": 22,
                    "description": "取近 N 根 K 线的最高价作为 trailing 基准",
                },
                "timeframe": {
                    "type": "string",
                    "title": "K 线周期",
                    "default": "1d",
                    "description": "如 4h / 1d / 1w(长线推荐日线)",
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
        self._atr_period: int = 22
        self._multiplier: float = 3.0
        self._lookback: int = 22
        self._timeframe: str = "1d"
        self._amount: float = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._atr_period = int(config.get("atr_period", 22))
        self._multiplier = float(config.get("multiplier", 3.0))
        self._lookback = max(5, int(config.get("lookback", 22)))
        self._timeframe = config.get("timeframe", "1d")
        self._amount = float(config.get("amount", 0.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # ATR 需要 atr_period + 1 根,lookback 取最高价需 lookback 根
        min_len = max(self._atr_period, self._lookback) + 2
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        # 用倒数第二根作为"已完结"的最新 K 线(排除未完结的最后一根)
        completed = klines[:-1]
        if len(completed) < min_len - 1:
            return self.hold_signal(self._symbol, "已完结 K 线不足")

        highs = [float(k[2]) for k in completed if len(k) >= 4]
        lows = [float(k[3]) for k in completed if len(k) >= 4]
        closes = [float(k[4]) for k in completed if len(k) >= 5]

        # 计算 ATR
        atr_val = self.atr(highs, lows, closes, self._atr_period)
        if atr_val is None or atr_val <= 0:
            return self.hold_signal(self._symbol, "ATR 计算失败")

        # 取近 lookback 根的最高价(用于 trailing 止损基准)
        recent_highs = highs[-self._lookback :] if len(highs) >= self._lookback else highs
        highest = max(recent_highs) if recent_highs else closes[-1]

        # 吊灯止损线 = 最高价 - multiplier * ATR
        chandelier_exit = highest - self._multiplier * atr_val

        price = self._get_last_price(market_data, self._symbol) or closes[-1]
        pos = self._get_position(positions, self._symbol)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        # 是否创新高(近 lookback 根最高价被突破)
        # 简化:用当前价与近 lookback 根最高价比较
        is_new_high = price >= highest * 0.999  # 容忍 0.1% 噪声

        # 跌破吊灯止损线 → 平仓
        if has_long and price < chandelier_exit:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.75,
                reason=(
                    f"跌破吊灯止损: price={price:.4f} < exit={chandelier_exit:.4f}"
                    f" (highest={highest:.4f}, ATR={atr_val:.4f})"
                ),
                extra={
                    "chandelier_exit": chandelier_exit,
                    "highest": highest,
                    "atr": atr_val,
                    "price": price,
                },
            )
        # 创新高且空仓 → 顺势买入(止损线即吊灯止损)
        if is_new_high and not has_long:
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                stop_loss=chandelier_exit,
                confidence=0.7,
                reason=(
                    f"创新高顺势买入: price={price:.4f} >= highest={highest:.4f},"
                    f" 止损={chandelier_exit:.4f}"
                ),
                extra={
                    "chandelier_exit": chandelier_exit,
                    "highest": highest,
                    "atr": atr_val,
                    "is_new_high": True,
                    "price": price,
                },
            )
        # 持仓中但未触发止损 → 持有
        if has_long:
            return self.hold_signal(
                self._symbol,
                f"持仓中: price={price:.4f} exit={chandelier_exit:.4f} (trailing)",
            )
        return self.hold_signal(
            self._symbol,
            (
                f"空仓观望: price={price:.4f} 未创新高(highest={highest:.4f}),"
                f" 止损线={chandelier_exit:.4f}"
            ),
        )


__all__ = ["ChandelierExitStrategy"]
