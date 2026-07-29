"""插件总线框架。

提供可扩展的插件体系,覆盖交易所连接器 / 策略 / AI 引擎 / 风控规则 / 数据源 /
通知 / 数据清洗 / 指标 / 回测引擎 / 优化器 / 主题 / UI 组件十二大维度。
核心入口:

- ``PluginManager``:插件管理器单例,负责注册 / 加载 / 卸载 / 热加载 / 目录监听;
- ``PluginBase`` 及各类型基类:插件实现的统一契约;
- ``PluginType`` / ``PluginMetadata``:插件分类与元数据;
- ``PluginRegistry``:插件元数据注册表(市场浏览与搜索)。

典型用法::

    from plugins import get_plugin_manager, PluginType

    manager = get_plugin_manager()
    await manager.load_all()
    connectors = manager.get_plugins(PluginType.connector)
"""

from __future__ import annotations

from plugins.base import (
    AIEnginePlugin,
    BacktestEnginePlugin,
    BacktestResult,
    CleanedData,
    ConnectorPlugin,
    DataCleanerPlugin,
    DataSourcePlugin,
    Decision,
    IndicatorPlugin,
    NotifierPlugin,
    OptResult,
    OptimizerPlugin,
    PluginBase,
    PluginMetadata,
    PluginState,
    PluginType,
    RiskCheckResult,
    RiskRulePlugin,
    StrategyPlugin,
)
from plugins.manager import PluginManager, get_plugin_manager
from plugins.registry import PluginRegistry, get_registry, register_builtins

__all__ = [
    # 枚举与元数据
    "PluginType",
    "PluginState",
    "PluginMetadata",
    # 基类
    "PluginBase",
    "ConnectorPlugin",
    "StrategyPlugin",
    "AIEnginePlugin",
    "RiskRulePlugin",
    "DataSourcePlugin",
    "NotifierPlugin",
    # 新增 4 类后端插件基类
    "DataCleanerPlugin",
    "IndicatorPlugin",
    "BacktestEnginePlugin",
    "OptimizerPlugin",
    # 结果数据类
    "Decision",
    "RiskCheckResult",
    "CleanedData",
    "BacktestResult",
    "OptResult",
    # 管理器
    "PluginManager",
    "get_plugin_manager",
    # 注册表(市场浏览)
    "PluginRegistry",
    "get_registry",
    "register_builtins",
]
