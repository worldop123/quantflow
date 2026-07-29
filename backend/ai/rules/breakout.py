"""突破策略(N 周期高低点突破)。

计算 N 周期最高 / 最低价,价格突破 N 周期高点时买入(趋势启动),
跌破 N 周期低点时卖出平仓。可启用成交量放大确认,过滤假突破。

实现要点:
- 通道基于截至上一根收盘的 K 线计算(排除未完结的当前 K 线);
- 价格突破 channel_high 且(可选)成交量放大 -> 买入开仓;
- 价格跌破 channel_low 且持多仓 -> 卖出平仓;
- 成交量确认:当前 K 线成交量 > 前 N 周期均量。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType


class BreakoutStrategy(BaseStrategy):
    """突破策略:N 周期高低点突破建仓 / 平仓。"""

    metadata = PluginMetadata(
        name="breakout",
        version="0.1.0",
        type=PluginType.strategy,
        description="突破策略:N 周期高点突破买入、低点跌破卖出,可成交量确认",
        author="cc",
        dependencies=[],
        display_name="突破策略",
        display_name_en="Breakout",
        category="突破",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "title": "目标交易对", "description": "如 BTC/USDT"},
                "exchange": {"type": "string", "title": "目标交易所", "description": "如 binance / okx / bybit"},
                "window": {"type": "integer", "title": "突破周期", "minimum": 5, "default": 20, "description": "高低点回看周期"},
                "volume_confirm": {"type": "boolean", "title": "成交量确认", "default": True, "description": "启用后过滤假突破"},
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
        self._volume_confirm: bool = True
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
        self._volume_confirm = bool(config.get("volume_confirm", True))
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

        # 通道基于截至上一根收盘的 K 线(排除当前未完结 K 线)
        prev_klines = klines[-(self._window + 1) : -1]
        highs = [float(k[2]) for k in prev_klines if len(k) >= 6]
        lows = [float(k[3]) for k in prev_klines if len(k) >= 6]
        vols = [float(k[5]) for k in prev_klines if len(k) >= 6]
        if len(highs) < self._window:
            return self.hold_signal(self._symbol, "通道计算数据不足")

        channel_high = max(highs)
        channel_low = min(lows)

        price = self._get_last_price(market_data, self._symbol) or float(klines[-1][4])

        # 成交量确认:当前成交量 > 前 N 周期均量
        vol_ok = True
        avg_vol = 0.0
        cur_vol = 0.0
        if self._volume_confirm:
            avg_vol = sum(vols) / len(vols) if vols else 0.0
            cur_vol = float(klines[-1][5]) if len(klines[-1]) >= 6 else 0.0
            vol_ok = avg_vol <= 0 or cur_vol > avg_vol

        pos = self._get_position(positions, self._symbol, self._exchange or None)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        if price > channel_high and vol_ok and not has_long:
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                confidence=0.65,
                reason=(
                    f"价格 {price} 突破 {self._window} 周期高点 {channel_high:.4f}"
                    + (f"(量比 {cur_vol / avg_vol:.2f})" if avg_vol > 0 else "")
                ),
                extra={
                    "channel_high": channel_high,
                    "channel_low": channel_low,
                    "volume_confirmed": vol_ok,
                    "avg_volume": avg_vol,
                    "current_volume": cur_vol,
                    "price": price,
                },
            )
        if price < channel_low and has_long:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.6,
                reason=f"价格 {price} 跌破 {self._window} 周期低点 {channel_low:.4f},平仓",
                extra={
                    "channel_high": channel_high,
                    "channel_low": channel_low,
                    "price": price,
                },
            )
        return self.hold_signal(
            self._symbol,
            f"价格 {price} 位于通道内(low={channel_low:.4f}, high={channel_high:.4f})",
        )


__all__ = ["BreakoutStrategy"]
