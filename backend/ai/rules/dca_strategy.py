"""定投策略(Dollar-Cost Averaging)。

按固定时间间隔买入固定金额 / 数量的目标资产,平滑入场成本,适合长期看多的标的。

实现要点:
- ``interval_seconds`` 控制定投周期;
- ``amount_per_buy`` 为每次买入数量(基础币种),``max_total_amount`` 为累计上限;
- 上次定投时间与累计买入量保存在内存(单实例状态);
- 到期且未达上限时产出 buy 信号,否则 hold。
"""

from __future__ import annotations

import time
from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from plugins.base import PluginMetadata, PluginType


class DCAStrategyPlugin(BaseStrategy):
    """定投策略:定期定额买入。"""

    metadata = PluginMetadata(
        name="dca_strategy",
        version="0.1.0",
        type=PluginType.strategy,
        description="定投策略:按固定周期定额买入,平滑入场成本",
        author="cc",
        dependencies=[],
        display_name="定投策略",
        display_name_en="DCA",
        category="定投",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "title": "目标交易对", "description": "如 BTC/USDT"},
                "interval_seconds": {
                    "type": "number",
                    "title": "定投间隔(秒)",
                    "minimum": 1,
                    "default": 86400,
                    "description": "86400=每日, 3600=每小时",
                },
                "amount_per_buy": {
                    "type": "number",
                    "title": "每次买入数量",
                    "minimum": 0,
                    "description": "每次买入的基础币数量",
                },
                "max_total_amount": {
                    "type": "number",
                    "title": "累计买入上限",
                    "minimum": 0,
                    "description": "累计买入上限(基础币种),0 表示不限",
                },
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._interval_sec: float = 86400.0
        self._amount_per_buy: float = 0.0
        self._max_total: float = 0.0
        self._last_buy_ts: float = 0.0
        self._accumulated: float = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._interval_sec = float(config.get("interval_seconds", 86400))
        self._amount_per_buy = float(config.get("amount_per_buy", 0.0))
        self._max_total = float(config.get("max_total_amount", 0.0))
        # 首次启动立即触发一次定投:把 last_buy 设为 0
        self._last_buy_ts = 0.0
        self._accumulated = 0.0

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        now = time.time()
        # 未到定投时间:持有
        if (now - self._last_buy_ts) < self._interval_sec:
            return self.hold_signal(self._symbol, "未到定投时间")

        # 累计上限校验
        if self._max_total > 0 and self._accumulated >= self._max_total:
            return self.hold_signal(
                self._symbol,
                f"已达累计上限 {self._accumulated} / {self._max_total}",
            )

        price = self._get_last_price(market_data, self._symbol)
        if price is None:
            return self.hold_signal(self._symbol, "无最新价,跳过本次定投")

        # 计算本次买入量(不超过剩余上限)
        amount = self._amount_per_buy
        if self._max_total > 0:
            remaining = self._max_total - self._accumulated
            amount = min(amount, remaining)

        if amount <= 0:
            return self.hold_signal(self._symbol, "本次定投数量为 0")

        # 更新状态(信号被执行后才记账,此处乐观更新;若被风控拦截,下次仍会重试)
        self._last_buy_ts = now
        self._accumulated += amount

        return self._make_signal(
            action="buy",
            symbol=self._symbol,
            side="long",
            amount=amount,
            confidence=0.5,
            reason=f"定期定额买入,累计 {self._accumulated}",
            extra={
                "price": price,
                "accumulated": self._accumulated,
                "last_buy_ts": self._last_buy_ts,
            },
        )


__all__ = ["DCAStrategyPlugin"]
