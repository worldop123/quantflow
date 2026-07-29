"""内置插件:基础设施类插件的默认实现。

- ``ccxt_connector``:CCXT 交易所连接器(包装 ConnectionManager);
- ``market_data_source``:行情数据源(包装 MarketDataSubscriber + 行情总线);
- ``feishu_notifier``:飞书通知渠道(适配 NotifierPlugin);
- ``ta_indicator_plugin``:基于 ta 库的技术指标计算器(IndicatorPlugin,);
- ``pandera_cleaner_plugin``:基于 pandera 的 K 线数据清洗器(DataCleanerPlugin,);
- ``simple_backtest_plugin``:轻量级 K 线驱动回测引擎(BacktestEnginePlugin,);
- ``ga_optimizer_plugin``:基于 DEAP 的 GA 参数优化器适配器(OptimizerPlugin,)。

这些插件仅做适配层,不修改 execution / market_data / ai 核心逻辑,保证向后兼容。
"""

from __future__ import annotations
