"""VWAP 均值回归策略 —— 机构日内交易经典策略。

来源:VWAP(Volume Weighted Average Price)是机构日内执行基准价,
广泛见于华尔街算法交易实现与 GitHub 量化社区(如 humdingers / algorithmic-trading)。

策略逻辑:
- 计算 VWAP = 累计(典型价 * 成交量)/ 累计成交量;
  - 典型价 TP = (high + low + close) / 3;
- 价格偏离 VWAP 超过 N 个标准差(过度偏离)→ 期望回归买入 / 卖出:
  - 价格远低于 VWAP - k*std(超卖) → 买入开多;
  - 价格远高于 VWAP + k*std(超买) → 卖出平仓;
- 价格回归到 VWAP 附近 → 平仓止盈。

特点:
- VWAP 是机构执行基准,具有强支撑 / 阻力作用;
- 标准差通道自适应:波动大时通道宽,避免频繁假信号;
- 适合日内(intraday)1m / 5m / 15m 周期;
- 注意:本实现为全序列累计 VWAP(无交易时段信息),适合持续运行的加密市场。
"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from plugins.base import PluginMetadata, PluginType


class VWAPReversionStrategy(BaseStrategy):
    """VWAP 均值回归策略(标准差通道)。"""

    metadata = PluginMetadata(
        name="vwap_reversion",
        version="0.1.0",
        type=PluginType.strategy,
        description=(
            "VWAP 均值回归:价格偏离 VWAP ± N 标准差时反向交易,"
            "回归到 VWAP 平仓止盈,机构日内策略"
        ),
        author="opensource",
        dependencies=[],
        display_name="VWAP 均值回归",
        display_name_en="VWAP Reversion",
        category="均值回归",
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
                    "title": "VWAP 回看窗口",
                    "minimum": 10,
                    "default": 60,
                    "description": "近 N 根 K 线计算 VWAP 与标准差",
                },
                "entry_std": {
                    "type": "number",
                    "title": "入场标准差倍数",
                    "minimum": 0.5,
                    "default": 2.0,
                    "description": "价格偏离 VWAP 超过 N 倍标准差触发入场",
                },
                "exit_std": {
                    "type": "number",
                    "title": "止盈标准差倍数",
                    "minimum": 0,
                    "default": 0.0,
                    "description": "价格回归到 VWAP ± N 倍标准差内止盈(0=回到 VWAP)",
                },
                "timeframe": {
                    "type": "string",
                    "title": "K 线周期",
                    "default": "15m",
                    "description": "如 5m / 15m / 1h(日内推荐 15m)",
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
                    "description": "动态止损 ATR 周期",
                },
                "atr_stop_multiple": {
                    "type": "number",
                    "title": "ATR 止损倍数",
                    "minimum": 0,
                    "default": 2.0,
                    "description": "止损 = 入场价 - 倍数 * ATR",
                },
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._lookback: int = 60
        self._entry_std: float = 2.0
        self._exit_std: float = 0.0
        self._timeframe: str = "15m"
        self._amount: float = 0.0
        self._atr_period: int = 14
        self._atr_stop_multiple: float = 2.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._lookback = max(10, int(config.get("lookback", 60)))
        self._entry_std = float(config.get("entry_std", 2.0))
        self._exit_std = float(config.get("exit_std", 0.0))
        self._timeframe = config.get("timeframe", "15m")
        self._amount = float(config.get("amount", 0.0))
        self._atr_period = int(config.get("atr_period", 14))
        self._atr_stop_multiple = float(config.get("atr_stop_multiple", 2.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        min_len = self._lookback + 2
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        # 取最近 lookback + 1 根(不含未完结的最后一根)
        window = klines[-(self._lookback + 1) : -1]
        if len(window) < self._lookback:
            return self.hold_signal(self._symbol, "VWAP 窗口数据不足")

        # 计算窗口内的 VWAP 与价格标准差
        tps: list[float] = []
        volumes: list[float] = []
        closes: list[float] = []
        for k in window:
            if len(k) < 6:
                continue
            h = float(k[2])
            l = float(k[3])
            c = float(k[4])
            v = float(k[5])
            tps.append((h + l + c) / 3.0)
            volumes.append(v)
            closes.append(c)
        if not tps or sum(volumes) == 0:
            return self.hold_signal(self._symbol, "VWAP 计算失败(无成交量)")

        cum_pv = sum(tps[i] * volumes[i] for i in range(len(tps)))
        cum_v = sum(volumes)
        vwap = cum_pv / cum_v if cum_v > 0 else closes[-1]

        # 价格相对 VWAP 的标准差(用 close 序列)
        n = len(closes)
        if n < 2:
            return self.hold_signal(self._symbol, "标准差计算数据不足")
        # 围绕 VWAP 的方差(VWAP reversion 策略以 VWAP 为均值参考)
        variance = sum((c - vwap) ** 2 for c in closes) / n
        std = variance ** 0.5

        upper_entry = vwap + self._entry_std * std
        lower_entry = vwap - self._entry_std * std
        upper_exit = vwap + self._exit_std * std
        lower_exit = vwap - self._exit_std * std

        price = self._get_last_price(market_data, self._symbol) or closes[-1]
        pos = self._get_position(positions, self._symbol)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        # ATR 止损
        highs = [float(k[2]) for k in klines if len(k) >= 4]
        lows = [float(k[3]) for k in klines if len(k) >= 4]
        all_closes = self.closes_from_klines(klines)
        atr_val = self.atr(highs, lows, all_closes, self._atr_period)
        stop_loss = None
        if atr_val is not None and atr_val > 0:
            stop_loss = price - self._atr_stop_multiple * atr_val

        # 入场:价格低于下轨(超卖回归)
        if price < lower_entry and not has_long:
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                stop_loss=stop_loss,
                confidence=0.65,
                reason=(
                    f"VWAP 超卖回归: price={price:.4f} < "
                    f"VWAP-{self._entry_std}σ={lower_entry:.4f}"
                    f" (VWAP={vwap:.4f}, σ={std:.4f})"
                ),
                extra={
                    "vwap": vwap,
                    "std": std,
                    "upper_entry": upper_entry,
                    "lower_entry": lower_entry,
                    "price": price,
                },
            )
        # 止盈:价格回归到 VWAP 附近(exit_std 区间内)
        if has_long and lower_exit <= price <= upper_exit:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.6,
                reason=(
                    f"VWAP 回归止盈: price={price:.4f} 回到 VWAP={vwap:.4f} 附近"
                ),
                extra={
                    "vwap": vwap,
                    "std": std,
                    "upper_exit": upper_exit,
                    "lower_exit": lower_exit,
                    "price": price,
                },
            )
        # 止损:价格继续下跌远离 VWAP(回归失败)
        if has_long and atr_val is not None and stop_loss is not None and price <= stop_loss:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.7,
                reason=(
                    f"VWAP 回归失败止损: price={price:.4f} <= "
                    f"ATR 止损={stop_loss:.4f}"
                ),
                extra={
                    "vwap": vwap,
                    "std": std,
                    "stop_loss": stop_loss,
                    "atr": atr_val,
                    "price": price,
                },
            )
        return self.hold_signal(
            self._symbol,
            (
                f"无信号: price={price:.4f} VWAP={vwap:.4f} "
                f"band=[{lower_entry:.4f}, {upper_entry:.4f}]"
            ),
        )


__all__ = ["VWAPReversionStrategy"]
