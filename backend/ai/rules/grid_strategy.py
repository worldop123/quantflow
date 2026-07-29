"""网格策略插件。

将价格区间 [lower, upper] 等分为 ``grid_count`` 个网格,价格每下穿一条网格线
买入 ``per_grid_amount``,每上穿一条网格线卖出。适合震荡行情。

实现要点:
- 网格线在 ``initialize`` 时按配置预计算;
- 每次决策根据最新价相对网格线的位置,与上次所在网格区间对比,判定穿越方向;
- 上次网格区间索引保存在内存(单实例状态);多交易员场景由 TraderEngine 为每个
  交易员加载独立插件实例,天然隔离;
- 网格节点持仓可用幽灵持仓(``is_ghost=True``)持久化追踪,此处仅产出信号。
"""

from __future__ import annotations

import logging
from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from plugins.base import PluginMetadata, PluginType

logger = logging.getLogger(__name__)


class GridStrategyPlugin(BaseStrategy):
    """网格策略:震荡行情逢低买逢高卖。"""

    metadata = PluginMetadata(
        name="grid_strategy",
        version="0.1.0",
        type=PluginType.strategy,
        description="网格策略:区间等分,下穿买入 / 上穿卖出",
        author="cc",
        dependencies=[],
        display_name="网格策略",
        display_name_en="Grid",
        category="网格",
        config_schema={
            "type": "object",
            "properties": {
                "lower_price": {"type": "number", "title": "价格下界", "description": "网格下界价格;留空则从行情自动推导"},
                "upper_price": {"type": "number", "title": "价格上界", "description": "网格上界价格;留空则从行情自动推导"},
                "grid_count": {"type": "integer", "title": "网格数量", "minimum": 2, "default": 10, "description": "区间等分网格数,2-100 之间"},
                "per_grid_amount": {"type": "number", "title": "每格下单数量", "minimum": 0, "default": 0.001, "description": "每穿一条网格线下单的基础币数量"},
                "timeframe": {"type": "string", "title": "K 线周期", "default": "1m", "description": "如 1m / 5m / 15m / 1h"},
                "symbol": {"type": "string", "title": "目标交易对", "description": "如 BTC/USDT"},
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._grid_lines: list[float] = []
        self._symbol: str = ""
        self._per_grid_amount: float = 0.0
        # 上次所在网格区间索引(第 i 个区间位于 grid_lines[i] 与 grid_lines[i+1] 之间)
        self._last_band: int | None = None
        # 是否待从行情数据自动推导网格区间(配置未提供 lower/upper 时启用)
        self._auto_range: bool = False
        self._grid_count: int = 10
        # 2026-07-27:per_grid_amount 未配置时从 capital_usd 自动推算
        self._auto_amount: bool = False
        self._capital_usd: float = 0.0
        # 2026-07-28:网格策略使用的 K 线周期(与交易员配置对齐,不再硬编码 1m)
        self._timeframe: str = "1m"

    def _ensure_grid_from_market(self, market_data: dict[str, Any]) -> bool:
        """若启用自动区间且尚未生成网格线,从最近 K 线高低点推导。

        2026-07-28 修复:此前硬编码 "1m" 取 K 线,与交易员配置的 timeframe 不匹配,
        且区间只在首次生成不更新 → 价格突破后永远 "超出网格范围" 不交易。
        现改为:用交易员配置的 timeframe 取 K 线;每次调用都检查当前价格是否在
        区间内,超出时自动重建区间(跟踪最新波动范围)。

        Returns:
            True 表示网格已就绪;False 表示数据不足。
        """
        if not self._auto_range:
            return True
        # 2026-07-28:用交易员配置的 timeframe 取 K 线(不再硬编码 1m)
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        price = self._get_last_price(market_data, self._symbol)

        # 已有网格线:检查价格是否超出,超出则重建(跟踪波动范围)
        if self._grid_lines and price is not None and price > 0:
            if self._grid_lines[0] <= price <= self._grid_lines[-1]:
                return True  # 价格在区间内,网格有效
            # 价格超出范围 → 重建区间(避免永远 HOLD)
            logger.info(
                "网格策略 %s: 价格 %s 超出区间 [%s, %s],重建网格",
                self._symbol, price, self._grid_lines[0], self._grid_lines[-1],
            )
            self._grid_lines = []
            self._last_band = None  # 重置区间索引

        if not self._grid_lines:
            # 首次或重建:从 K 线高低点推导
            if not klines:
                if price is None or price <= 0:
                    return False
                # 无 K 线时用当前价 ±10% 作为兜底区间
                lower = price * 0.9
                upper = price * 1.1
            else:
                recent = klines[-100:]
                highs = [float(k[2]) for k in recent if len(k) >= 5]
                lows = [float(k[3]) for k in recent if len(k) >= 5]
                if not highs or not lows:
                    return False
                hh = max(highs)
                ll = min(lows)
                if hh <= ll:
                    return False
                span = hh - ll
                # 2026-07-28:扩大缓冲区(5%→15%),避免小幅突破就重建
                lower = ll - span * 0.15
                upper = hh + span * 0.15
            gc = self._grid_count
            self._grid_lines = [
                lower + (upper - lower) * i / gc for i in range(gc + 1)
            ]
        return True

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        grid_count = int(config.get("grid_count", 10))
        if grid_count < 2:
            grid_count = 10
        self._grid_count = grid_count
        # lower_price / upper_price 可选:未提供时从行情自动推导(首次 generate_signal)
        lower = config.get("lower_price")
        upper = config.get("upper_price")
        if lower is not None and upper is not None:
            lower = float(lower)
            upper = float(upper)
            if upper <= lower:
                raise ValueError("网格参数非法:需 upper > lower")
            self._auto_range = False
            self._grid_lines = [
                lower + (upper - lower) * i / grid_count for i in range(grid_count + 1)
            ]
        else:
            self._auto_range = True
            self._grid_lines = []
        # symbol 可选:未提供时用 symbols 首项,再兜底 BTC/USDT
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        # 2026-07-27 修复:per_grid_amount 未配置(或为 0)时从 capital_usd 自动推算。
        # 此前 config.get("per_grid_amount", 0.0) 默认 0.0,网格交易员
        # (capital_usd=1000 但未设 per_grid_amount)所有信号 amount=0.0 → 不下单。
        # 现改为:未配置时标记 _auto_amount,在 generate_signal 拿到价格后按
        # (capital_usd / grid_count) / price 推算每格下单量,确保实际成交。
        pga = config.get("per_grid_amount")
        if pga is not None:
            try:
                pga_f = float(pga)
            except (TypeError, ValueError):
                pga_f = 0.0
        else:
            pga_f = 0.0
        if pga_f > 0:
            self._per_grid_amount = pga_f
            self._auto_amount = False
        else:
            self._per_grid_amount = 0.0
            self._auto_amount = True
        self._capital_usd = float(config.get("capital_usd", 0) or 0)
        # 2026-07-28:读取交易员配置的 timeframe(不再硬编码 1m)
        self._timeframe = config.get("timeframe", "1m")
        self._last_band = None

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        price = self._get_last_price(market_data, self._symbol)
        if price is None:
            return self.hold_signal(self._symbol, "无最新价")

        # 2026-07-27:per_grid_amount 未配置时从 capital_usd + 当前价自动推算。
        # 每格分配 capital_usd / grid_count 的 USDT 额度,换算为基础币数量。
        # 例:capital_usd=1000, grid_count=10, BTC price=65000
        #   → 每格 100 USDT → 100/65000 ≈ 0.00154 BTC
        # 兜底 0.001 防止 capital_usd=0 时完全不下单(至少能测试下单链路)。
        if self._auto_amount and self._per_grid_amount == 0.0 and price > 0:
            if self._capital_usd > 0:
                self._per_grid_amount = (
                    self._capital_usd / self._grid_count / price
                )
            else:
                self._per_grid_amount = 0.001
            logger.info(
                "网格策略 %s: 自动推算 per_grid_amount=%.6f "
                "(capital_usd=%.2f, grid_count=%d, price=%.4f)",
                self._symbol, self._per_grid_amount,
                self._capital_usd, self._grid_count, price,
            )

        # 自动区间模式:首次需从行情推导网格线
        if not self._ensure_grid_from_market(market_data):
            return self.hold_signal(self._symbol, "网格区间待行情数据推导,暂持有")

        # 超出网格范围:不操作(避免单边行情持续加仓)
        if price < self._grid_lines[0] or price > self._grid_lines[-1]:
            self._last_band = None
            return self.hold_signal(self._symbol, f"价格 {price} 超出网格范围")

        band = self._locate_band(price)
        if band is None:
            return self.hold_signal(self._symbol, "无法定位网格区间")

        if self._last_band is None:
            # 首次进入:仅记录,不操作
            self._last_band = band
            return self.hold_signal(self._symbol, "网格策略初始化,记录基准区间")

        moved = band - self._last_band
        self._last_band = band

        if moved > 0:
            # 上穿:卖出
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=self._per_grid_amount * moved,
                confidence=0.6,
                reason=f"价格上穿 {moved} 个网格区间,卖出",
                extra={"band": band, "price": price, "grid_lines": self._grid_lines},
            )
        if moved < 0:
            # 下穿:买入
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._per_grid_amount * (-moved),
                confidence=0.6,
                reason=f"价格下穿 {-moved} 个网格区间,买入",
                extra={"band": band, "price": price, "grid_lines": self._grid_lines},
            )
        return self.hold_signal(self._symbol, "价格未穿越网格线")

    def _locate_band(self, price: float) -> int | None:
        """定位价格所在的网格区间索引(i 表示位于 [line_i, line_{i+1}))。"""
        for i in range(len(self._grid_lines) - 1):
            if self._grid_lines[i] <= price < self._grid_lines[i + 1]:
                return i
        # 恰好等于上界
        if price == self._grid_lines[-1]:
            return len(self._grid_lines) - 2
        return None


__all__ = ["GridStrategyPlugin"]
