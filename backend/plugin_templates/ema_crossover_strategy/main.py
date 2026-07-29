"""EMA 交叉策略插件示例(单文件)。

本示例演示如何开发一个完整的策略插件,涵盖:
- 继承 BaseStrategy 复用 15+ 内置技术指标(SMA/EMA/RSI/MACD/BOLL/KDJ/...)
- 通过 metadata.config_schema 声明可调参数(前端渲染表单)
- 通过 ui_manifest 声明自定义 UI 视图(信号列表 + 收益图表)
- 在 initialize 中读取配置、在 generate_signal 中产出信号
- 用 _make_signal / hold_signal 构造信号(自动填 source)
- 安全合规:不导入 subprocess/ctypes/pickle 等(通过 H13 沙箱预检)

策略逻辑(教学用,非生产级):
- 计算 EMA(fast) 与 EMA(slow);
- fast 上穿 slow(金叉)→ 买入开多;
- fast 下穿 slow(死叉)→ 卖出平仓;
- 其余情形持有。

可热加载:
    curl -X POST http://localhost:8000/api/v1/plugins/reload \
      -H "Authorization: Bearer <token>" \
      -d '{"plugin_path": "/app/plugins/external/ema_crossover_strategy/main.py"}'
"""
from __future__ import annotations

import logging
from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from plugins.base import PluginMetadata, PluginState, PluginType

logger = logging.getLogger(__name__)


class EMACrossoverStrategy(BaseStrategy):
    """EMA(fast) 与 EMA(slow) 金叉买入 / 死叉卖出。

    教学要点:
    1. metadata 是 frozen dataclass,声明插件元信息与配置 schema;
    2. config_schema 用 JSON Schema 子集,前端渲染为表单;
    3. ui_manifest 声明自定义 UI(信号列表 + 收益图表);
    4. BaseStrategy 已实现 initialize/start/stop/health_check 通用版本,
       子类只需覆写 generate_signal 与 get_config_schema;
    5. _make_signal 自动填 source=metadata.name,且 confidence 自动 clamp 到 [0,1]。
    """

    metadata = PluginMetadata(
        name="ema_crossover_strategy_example",
        version="0.1.0",
        type=PluginType.strategy,
        description="示例:EMA 金叉/死叉策略(教学用,演示插件开发完整流程)",
        author="quantflow-docs",
        dependencies=[],  # 无依赖,纯策略
        display_name="EMA 金叉(示例)",
        display_name_en="EMA Crossover (Example)",
        category="趋势",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "title": "交易对",
                    "default": "BTC/USDT",
                    "description": "ccxt 统一符号",
                },
                "exchange": {
                    "type": "string",
                    "title": "交易所",
                    "default": "binance",
                },
                "timeframe": {
                    "type": "string",
                    "title": "K 线周期",
                    "enum": ["1m", "5m", "15m", "1h", "4h", "1d"],
                    "default": "1h",
                },
                "fast": {
                    "type": "integer",
                    "title": "快线周期",
                    "minimum": 2,
                    "maximum": 100,
                    "default": 12,
                },
                "slow": {
                    "type": "integer",
                    "title": "慢线周期",
                    "minimum": 5,
                    "maximum": 200,
                    "default": 26,
                },
                "amount": {
                    "type": "number",
                    "title": "每次开仓数量",
                    "minimum": 0,
                    "default": 0.0,
                    "description": "基础币数量,0 表示由上层决策",
                },
            },
            "required": ["symbol", "timeframe"],
        },
        ui_manifest=[
            {
                "name": "signals",
                "title": "信号列表",
                "type": "table",
                "slot": "tab",
                "data_endpoint": "/api/v1/plugins/ema_crossover_strategy_example/signals",
                "refresh_sec": 10,
                "columns": [
                    {"key": "ts", "title": "时间", "format": "datetime"},
                    {"key": "action", "title": "动作"},
                    {"key": "price", "title": "价格", "format": "price"},
                    {"key": "reason", "title": "原因"},
                ],
            },
            {
                "name": "pnl_chart",
                "title": "收益曲线",
                "type": "chart",
                "chart_type": "line",
                "slot": "tab",
                "data_endpoint": "/api/v1/plugins/ema_crossover_strategy_example/pnl",
                "refresh_sec": 30,
            },
        ],
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = "BTC/USDT"
        self._exchange: str = ""
        self._timeframe: str = "1h"
        self._fast: int = 12
        self._slow: int = 26
        self._amount: float = 0.0
        # 状态:上一次的 EMA 值(用于判断金叉/死叉)
        self._prev_fast: float | None = None
        self._prev_slow: float | None = None

    async def initialize(self, config: dict[str, Any]) -> None:
        """注入配置并校验参数。

        注意:必须先调用 super().initialize(config) 注入 self._config,
        否则 BaseStrategy 的辅助方法可能因 _config 缺失而异常。
        """
        await super().initialize(config)
        self._symbol = config.get("symbol", "BTC/USDT")
        self._exchange = config.get("exchange", "")
        self._timeframe = config.get("timeframe", "1h")
        fast = int(config.get("fast", 12))
        slow = int(config.get("slow", 26))
        # 校验:快线必须短于慢线
        if fast >= slow:
            logger.warning(
                "fast=%d >= slow=%d,自动调整为 fast=12 / slow=26", fast, slow,
            )
            fast, slow = 12, 26
        self._fast = max(2, fast)
        self._slow = max(self._fast + 1, slow)
        self._amount = float(config.get("amount", 0.0))
        self._prev_fast = None
        self._prev_slow = None
        logger.info(
            "EMA 交叉策略初始化: symbol=%s tf=%s fast=%d slow=%d amount=%s",
            self._symbol, self._timeframe, self._fast, self._slow, self._amount,
        )

    def get_config_schema(self) -> dict[str, Any]:
        """返回配置 schema(覆盖 metadata.config_schema 中的策略参数)。"""
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        """生成交易信号。

        流程:
        1. 从 market_data 提取 K 线序列(不足则返回 hold);
        2. 用 BaseStrategy.ema() 计算 fast/slow EMA(纯函数,无外部依赖);
        3. 与上次值比较判断金叉(fast 上穿 slow)/ 死叉(fast 下穿 slow);
        4. 金叉且未持多仓 → 买入;死叉且持多仓 → 卖出;其余持有。
        """
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # 需要 slow + 1 根(slow 周期 EMA 需至少 slow 根数据,加 1 根用于比较)
        min_len = self._slow + 1
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        # 基于截至上一根收盘的数据计算(排除未完结的当前 K 线)
        closes = self.closes_from_klines(klines)
        closed_closes = closes[:-1]
        fast = self.ema(closed_closes, self._fast)
        slow = self.ema(closed_closes, self._slow)
        if fast is None or slow is None:
            return self.hold_signal(self._symbol, "指标计算中(数据仍不足)")

        price = self._get_last_price(market_data, self._symbol) or closes[-1]
        pos = self._get_position(positions, self._symbol, self._exchange or None)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        # 判断金叉/死叉(需要历史值)
        prev_fast = self._prev_fast
        prev_slow = self._prev_slow
        # 更新历史值(用于下次比较)
        self._prev_fast = fast
        self._prev_slow = slow

        golden_cross = (
            prev_fast is not None
            and prev_slow is not None
            and prev_fast <= prev_slow
            and fast > slow
        )
        death_cross = (
            prev_fast is not None
            and prev_slow is not None
            and prev_fast >= prev_slow
            and fast < slow
        )

        if golden_cross and not has_long:
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,  # 市价跟进
                confidence=0.65,
                reason=(
                    f"EMA{self._fast}={fast:.2f} 上穿 EMA{self._slow}={slow:.2f}"
                    f"(金叉,price={price:.2f})"
                ),
                extra={
                    "fast": fast,
                    "slow": slow,
                    "prev_fast": prev_fast,
                    "prev_slow": prev_slow,
                    "price": price,
                    "cross_type": "golden",
                },
            )

        if death_cross and has_long:
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="long",
                amount=self._amount,
                price=None,
                confidence=0.65,
                reason=(
                    f"EMA{self._fast}={fast:.2f} 下穿 EMA{self._slow}={slow:.2f}"
                    f"(死叉,price={price:.2f})"
                ),
                extra={
                    "fast": fast,
                    "slow": slow,
                    "prev_fast": prev_fast,
                    "prev_slow": prev_slow,
                    "price": price,
                    "cross_type": "death",
                },
            )

        return self.hold_signal(
            self._symbol,
            reason=f"无金叉/死叉(fast={fast:.2f}, slow={slow:.2f})",
        )


__all__ = ["EMACrossoverStrategy"]
