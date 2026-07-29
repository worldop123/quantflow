"""回测策略包:内置策略自动注册 + 公共接口导出。

导入本包即自动注册 3 个内置策略(RSI / SMA 交叉 / Bollinger)到全局注册表。
"""

from __future__ import annotations

from backtest.strategies.base import BacktestStrategy
from backtest.strategies.bollinger_strategy import BollingerStrategy
from backtest.strategies.registry import BacktestStrategyRegistry, get_registry
from backtest.strategies.rsi_strategy import RSIStrategy
from backtest.strategies.sma_strategy import SMAStrategy


def _register_builtins() -> None:
    """注册全部内置回测策略到全局注册表。

    在包导入时自动调用;重复导入安全(register 以最新为准)。
    """
    registry = get_registry()
    for strategy_class in (RSIStrategy, SMAStrategy, BollingerStrategy):
        registry.register(strategy_class)


# 导入即注册
_register_builtins()


__all__ = [
    "BacktestStrategy",
    "BacktestStrategyRegistry",
    "get_registry",
    "RSIStrategy",
    "SMAStrategy",
    "BollingerStrategy",
]
