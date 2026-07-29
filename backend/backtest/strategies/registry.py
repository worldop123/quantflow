"""回测策略注册表:管理 BacktestStrategy 子类的发现与查询。

设计目标(GI-2 阶段 2.1):
- **与 PluginRegistry 区分**:`plugins/registry.py` 的 `PluginRegistry` 管理运行态插件
  (实盘交易/通知/连接器,有生命周期 initialize/start/stop);本注册表只管理回测策略
  (纯信号生成,无运行态生命周期),职责单一,避免概念混淆。
- **单例模式**:全局唯一注册表,供路由层 ``/api/v1/backtest/strategies`` 查询。
- **自动注册**:`backtest/strategies/__init__.py` 导入时自动注册内置策略。

对外接口:
- ``register(strategy_class)``:注册策略类。
- ``get(name)``:按名获取策略类(返回 type[BacktestStrategy] | None)。
- ``list_strategies()``:返回所有已注册策略的元信息(供 API)。
- ``create(name, params)``:实例化策略并合并默认参数。
"""

from __future__ import annotations

import logging
from typing import Any

from backtest.strategies.base import BacktestStrategy

logger = logging.getLogger(__name__)


class BacktestStrategyRegistry:
    """回测策略注册表(单例)。"""

    _instance: BacktestStrategyRegistry | None = None

    def __init__(self) -> None:
        # name -> strategy class
        self._strategies: dict[str, type[BacktestStrategy]] = {}

    @classmethod
    def get_instance(cls) -> BacktestStrategyRegistry:
        """返回(惰性创建)全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例(主要用于测试)。"""
        cls._instance = None

    # ---- 注册 / 注销 ----

    def register(self, strategy_class: type[BacktestStrategy]) -> None:
        """注册策略类。

        重复注册同名策略以最新为准(便于热替换/版本升级)。
        策略类必须有非空 ``name`` 类属性。
        """
        name = strategy_class.name
        if not name:
            logger.warning("[backtest_registry] 策略类 %s 未设置 name,跳过注册", strategy_class)
            return
        existing = self._strategies.get(name)
        if existing is not None and existing is not strategy_class:
            logger.debug("[backtest_registry] 策略 %s 已存在,覆盖为 %s", name, strategy_class)
        self._strategies[name] = strategy_class
        logger.info("[backtest_registry] 已注册回测策略: %s", name)

    def unregister(self, name: str) -> bool:
        """移除策略;不存在返回 False。"""
        removed = self._strategies.pop(name, None)
        return removed is not None

    # ---- 查询 ----

    def get(self, name: str) -> type[BacktestStrategy] | None:
        """按名获取策略类;不存在返回 None。"""
        return self._strategies.get(name)

    def list_names(self) -> list[str]:
        """返回所有已注册策略名(升序)。"""
        return sorted(self._strategies.keys())

    def list_strategies(self) -> list[dict[str, Any]]:
        """返回所有策略的元信息(供 API 响应)。

        每项含 name/description/category/config_schema/default_params。
        """
        infos: list[dict[str, Any]] = []
        for strategy_class in self._strategies.values():
            try:
                infos.append(strategy_class().get_info())
            except Exception as exc:  # noqa: BLE001 - 单策略实例化失败不影响其他
                logger.warning("[backtest_registry] 策略 %s 元信息获取失败: %s", strategy_class, exc)
        # 按 name 升序,便于前端稳定展示
        infos.sort(key=lambda x: x.get("name", ""))
        return infos

    # ---- 实例化 ----

    def create(
        self, name: str, params: dict[str, Any] | None = None
    ) -> tuple[BacktestStrategy, dict[str, Any]] | None:
        """实例化策略并合并默认参数。

        Args:
            name: 策略名(需已注册)。
            params: 用户传入的参数(与默认值合并,用户值优先)。

        Returns:
            (strategy_instance, merged_params);策略不存在返回 None。
        """
        strategy_class = self._strategies.get(name)
        if strategy_class is None:
            return None
        instance = strategy_class()
        default_params = instance.get_default_params()
        merged = {**default_params, **(params or {})}
        return instance, merged

    def __len__(self) -> int:
        return len(self._strategies)


def get_registry() -> BacktestStrategyRegistry:
    """返回全局回测策略注册表单例。"""
    return BacktestStrategyRegistry.get_instance()


__all__ = ["BacktestStrategyRegistry", "get_registry"]
