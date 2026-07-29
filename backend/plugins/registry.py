"""插件元数据注册表(市场浏览)+ 内置插件自动注册。

本模块提供两层能力:

1. ``PluginRegistry``:插件元数据注册表(独立于 ``PluginManager`` 的运行态实例)。
   - 收集所有可发现插件的元数据(name / version / author / type / description /
     config_schema / dependencies),供插件市场浏览、搜索、详情查询;
   - 内置插件通过 ``register_builtins`` 自动注册到 ``PluginManager``(运行态)与
     ``PluginRegistry``(元数据);
   - 外部插件(entry_points)与热加载插件在注册时同步登记到 registry;
   - 提供 ``list_plugins(type)`` / ``get_plugin_info(id)`` / ``search_plugins(q)``
     查询接口,供 API 路由(``/api/v1/plugins/registry``)消费。

2. ``register_builtins(manager)``:向 ``PluginManager`` 注册全部内置插件类
   (保留原有函数签名,向后兼容 ``load_all`` 流程)。

设计要点:
- registry 单例(``get_registry()``)与 manager 单例解耦:registry 只关心元数据,
  manager 关心运行态实例;二者通过 ``register`` 钩子同步;
- 内置插件导入失败(可选依赖缺失)不影响其他插件,降级日志;
- 搜索匹配 name / description / author 三字段(大小写不敏感)。
"""

from __future__ import annotations

import logging
from dataclasses import asdict, is_dataclass
from typing import Any

from plugins.base import PluginBase, PluginMetadata, PluginType
from plugins.manager import PluginManager

logger = logging.getLogger(__name__)


# ---------------- 内置插件清单 ----------------

# (module_path, class_name):全部内置插件类,供 register_builtins 与 registry 登记用
# 新增内置插件时在此追加即可,无需修改其他位置。
_BUILTIN_PLUGINS: list[tuple[str, str]] = [
    # 基础设施
    ("plugins.builtin.ccxt_connector", "CCXTConnectorPlugin"),
    ("plugins.builtin.market_data_source", "MarketDataSourcePlugin"),
    # 策略
    ("ai.rules.grid_strategy", "GridStrategyPlugin"),
    ("ai.rules.dca_strategy", "DCAStrategyPlugin"),
    ("ai.rules.trend_strategy", "TrendStrategyPlugin"),
    ("ai.rules.arbitrage_strategy", "ArbitrageStrategyPlugin"),
    ("ai.rules.ai_adaptive", "AIAdaptiveStrategy"),
    # ---- 新增 4 类策略插件(均值回归 / 动量 / 突破 / 海龟)----
    ("ai.rules.mean_reversion", "MeanReversionStrategy"),
    ("ai.rules.momentum", "MomentumStrategy"),
    ("ai.rules.breakout", "BreakoutStrategy"),
    ("ai.rules.turtle", "TurtleStrategy"),
    # ---- Solo-016 S-9:开源策略集合(8 个 GitHub 社区经典策略)----
    # 详见 ai/rules/opensource/__init__.py 模块文档。涵盖趋势 / 均值回归 / 突破 / 动量四大风格,
    # 纯 Python 实现(基于 BaseStrategy 内置指标),无第三方依赖,开箱即用。
    ("ai.rules.opensource.ma_crossover", "MACrossoverStrategy"),
    ("ai.rules.opensource.macd_strategy", "MACDCrossoverStrategy"),
    ("ai.rules.opensource.supertrend", "SupertrendStrategy"),
    ("ai.rules.opensource.bollinger_squeeze", "BollingerSqueezeStrategy"),
    ("ai.rules.opensource.dual_thrust", "DualThrustStrategy"),
    ("ai.rules.opensource.rsi_divergence", "RSIDivergenceStrategy"),
    ("ai.rules.opensource.vwap_reversion", "VWAPReversionStrategy"),
    ("ai.rules.opensource.chandelier_exit", "ChandelierExitStrategy"),
    # ---- Solo-010:现货低买高卖策略(2026-07-26)----
    # 单交易所内低买高卖,多周期联合分析,分批建仓,动态止盈止损,
    # 卖出前校验扣费后净利润 > 0,DeepSeek-v4-flash 高频决策增强,全币种支持。
    # 详见 ai/rules/spot_low_buy_high_sell.py 模块文档。
    ("ai.rules.spot_low_buy_high_sell", "SpotLowBuyHighSellStrategy"),
    # AI 决策引擎
    ("ai.agents.trading_agents_plugin", "TradingAgentsPlugin"),
    # 通知渠道
    ("plugins.builtin.feishu_notifier", "FeishuNotifierPlugin"),
    # ---- 新增 4 类内置插件(指标 / 清洗 / 回测 / 优化) ----
    ("plugins.builtin.ta_indicator_plugin", "TAIndicatorPlugin"),
    ("plugins.builtin.pandera_cleaner_plugin", "PanderaCleanerPlugin"),
    ("plugins.builtin.simple_backtest_plugin", "SimpleBacktestPlugin"),
    ("plugins.builtin.ga_optimizer_plugin", "GAOptimizerAdapterPlugin"),
]


# ---------------- 元数据注册表 ----------------


class PluginRegistry:
    """插件元数据注册表(单例)。

    与 ``PluginManager`` 的区别:
    - ``PluginManager``:管理运行态(实例化 / 初始化 / 启停),关心插件是否可用;
    - ``PluginRegistry``:管理元数据(名称 / 版本 / 描述 / 配置 schema),关心
      插件市场浏览与搜索,不实例化。

    两者通过 ``register_metadata`` 钩子同步:``PluginManager.register`` 注册类时
    可同步调用 ``PluginRegistry.register_metadata`` 登记元数据;内置插件在
    ``register_builtins`` 中统一登记。
    """

    _instance: PluginRegistry | None = None

    def __init__(self) -> None:
        # plugin_id(name) -> PluginMetadata
        self._metadata: dict[str, PluginMetadata] = {}
        # plugin_id -> 来源标记("builtin" / "entry_point" / "hot_reload")
        self._sources: dict[str, str] = {}

    @classmethod
    def get_instance(cls) -> PluginRegistry:
        """返回(惰性创建)全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例(主要用于测试)。"""
        cls._instance = None

    # ---- 登记 / 注销 ----

    def register_metadata(
        self, meta: PluginMetadata, source: str = "builtin"
    ) -> None:
        """登记插件元数据。

        重复登记同名插件以最新为准(便于热替换 / 版本升级)。

        Args:
            meta: 插件元数据。
            source: 来源(builtin / entry_point / hot_reload)。
        """
        existing = self._metadata.get(meta.name)
        if existing is not None and existing is not meta:
            logger.debug(
                "registry:插件元数据 %s 已存在,覆盖为 v%s (source=%s)",
                meta.name,
                meta.version,
                source,
            )
        self._metadata[meta.name] = meta
        self._sources[meta.name] = source

    def unregister(self, plugin_id: str) -> bool:
        """移除插件元数据;不存在返回 False。"""
        removed = self._metadata.pop(plugin_id, None)
        self._sources.pop(plugin_id, None)
        return removed is not None

    # ---- 查询 ----

    def list_plugins(
        self, plugin_type: PluginType | str | None = None
    ) -> list[PluginMetadata]:
        """按类型列出插件元数据;``plugin_type=None`` 返回全部。

        Args:
            plugin_type: ``PluginType`` 枚举或字符串值(如 ``"connector"``)。
        """
        if plugin_type is None:
            return list(self._metadata.values())
        # 兼容枚举与字符串
        target = plugin_type.value if isinstance(plugin_type, PluginType) else str(plugin_type)
        return [
            m for m in self._metadata.values()
            if (m.type.value if isinstance(m.type, PluginType) else str(m.type)) == target
        ]

    def get_plugin_info(self, plugin_id: str) -> PluginMetadata | None:
        """按名获取插件元数据;不存在返回 None。"""
        return self._metadata.get(plugin_id)

    def get_source(self, plugin_id: str) -> str | None:
        """返回插件来源标记(builtin / entry_point / hot_reload);不存在返回 None。"""
        return self._sources.get(plugin_id)

    def search_plugins(self, query: str) -> list[PluginMetadata]:
        """搜索插件:匹配 name / description / author(大小写不敏感)。

        Args:
            query: 搜索关键词。

        Returns:
            匹配的插件元数据列表(name 升序)。
        """
        if not query:
            return list(self._metadata.values())
        q = query.lower()
        matched = [
            m for m in self._metadata.values()
            if q in m.name.lower()
            or q in (m.description or "").lower()
            or q in (m.author or "").lower()
        ]
        matched.sort(key=lambda m: m.name)
        return matched

    def list_types(self) -> list[str]:
        """列出所有插件类型(12 类,按枚举定义顺序)。"""
        return [t.value for t in PluginType]

    def to_dict(self, meta: PluginMetadata) -> dict[str, Any]:
        """PluginMetadata -> 可序列化字典(供 API 响应)。"""
        if is_dataclass(meta):
            d = asdict(meta)
            # type 字段转字符串
            t = d.get("type")
            d["type"] = t.value if isinstance(t, PluginType) else str(t)
            return d
        return {}

    def __len__(self) -> int:
        return len(self._metadata)


def get_registry() -> PluginRegistry:
    """返回全局 PluginRegistry 单例。"""
    return PluginRegistry.get_instance()


# ---------------- 内置插件注册 ----------------


def register_builtins(manager: PluginManager) -> None:
    """注册全部内置插件类到管理器 + 元数据注册表。

    采用惰性导入 + 容错注册:单个内置插件导入失败(如可选依赖缺失)不影响其他。
    成功注册的插件同步登记到 ``PluginRegistry``(供市场浏览)。
    """
    registry = get_registry()
    for module_path, class_name in _BUILTIN_PLUGINS:
        plugin_class = _safe_import(module_path, class_name)
        if plugin_class is None:
            continue
        # 注册到 manager(运行态)
        manager.register(plugin_class)
        # 同步登记元数据到 registry(市场浏览)
        meta = manager._get_metadata(plugin_class)  # noqa: SLF001 - 复用既有工具方法
        if meta is not None:
            registry.register_metadata(meta, source="builtin")


def _safe_import(
    module_path: str, class_name: str
) -> type[PluginBase] | None:
    """安全导入:导入失败时记录警告而非抛出(支持可选依赖降级)。"""
    try:
        import importlib

        module = importlib.import_module(module_path)
        plugin_class: type[PluginBase] = getattr(module, class_name)
        return plugin_class
    except Exception as exc:  # noqa: BLE001
        logger.warning("注册内置插件 %s.%s 失败(已跳过): %s", module_path, class_name, exc)
        return None


__all__ = [
    "PluginRegistry",
    "get_registry",
    "register_builtins",
]
