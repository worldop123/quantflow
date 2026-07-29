# 插件开发指南(Plugin Development)

> Crypto AI Trading SaaS 插件开发手册(接口与示例均来自 `backend/plugins/base.py`、
> `backend/plugins/manager.py` 与 `backend/ai/rules/` 真实代码)

## 一、插件系统概览

系统所有可扩展维度均为插件,统一由 `PluginManager`(`backend/plugins/manager.py`)管理,
共 **12 类插件**(`PluginType` 枚举):

| 类型 | 基类 | 职责 | 内置实现 |
|---|---|---|---|
| `connector` | `ConnectorPlugin` | 交易所连接器(下单 / 查询 / 持仓) | `CCXTConnectorPlugin` |
| `strategy` | `StrategyPlugin` | 交易策略(产出买卖信号) | grid/dca/trend/mean_reversion/momentum/breakout/turtle/arbitrage/ai_adaptive |
| `ai_engine` | `AIEnginePlugin` | AI 决策引擎(LLM / RL / 智能体) | `TradingAgentsPlugin` |
| `risk_rule` | `RiskRulePlugin` | 风控规则(下单前校验) | `risk/` 内置规则 |
| `data_source` | `DataSourcePlugin` | 数据源(行情 / 链上 / 链下) | `MarketDataSourcePlugin` |
| `notifier` | `NotifierPlugin` | 通知渠道 | 飞书/邮件/Telegram/Webhook/... |
| `data_cleaner` | `DataCleanerPlugin` | 数据清洗器 | `DataCleaner` |
| `indicator` | `IndicatorPlugin` | 技术指标计算器 | `ta` 库封装 |
| `backtest_engine` | `BacktestEnginePlugin` | 回测引擎 | 自研实现 |
| `optimizer` | `OptimizerPlugin` | 参数优化器(GA / 网格 / 贝叶斯) | `GAOptimizer` |
| `theme` | —(前端) | 前端主题 | `frontend/lib/themes/` |
| `ui_component` | —(前端) | 前端 UI 组件 | `frontend/lib/plugin-registry.ts` |

> `theme` / `ui_component` 为前端插件类型,后端仅在枚举中声明(便于统一注册表与市场浏览),
> 不提供后端基类。

## 二、插件基类与生命周期

所有插件继承 `PluginBase`(`backend/plugins/base.py`),需:

1. 通过类属性 `metadata` 返回 `PluginMetadata`(不可变,注册时确定);
2. 实现生命周期方法:`initialize(config)` / `start()` / `stop()` / `health_check()`。

### 2.1 状态机

```
pending -> initializing -> running -> stopped
                          \-> error
running -> stopped(正常停止) / error(运行期异常)
error   -> initializing(reload 后重新初始化)
```

状态由基类 `_state` 字段维护,子类通过受保护的 `_set_state()` 在生命周期方法内流转。

### 2.2 元数据(PluginMetadata)

```python
@dataclass(frozen=True)
class PluginMetadata:
    name: str               # 全系统唯一标识
    version: str            # 语义化版本(热加载与兼容性校验)
    type: PluginType        # 插件类型
    description: str = ""
    author: str = ""
    dependencies: list[str] = field(default_factory=list)   # 依赖的其他插件名(拓扑排序)
    config_schema: dict[str, Any] = field(default_factory=dict)  # 配置项 JSON Schema
```

### 2.3 生命周期方法

```python
class PluginBase(ABC):
    metadata: PluginMetadata  # 子类必须覆写

    @abstractmethod
    async def initialize(self, config: dict) -> None: ...  # 注入配置 / 建立连接
    @abstractmethod
    async def start(self) -> None: ...                     # 进入运行态
    @abstractmethod
    async def stop(self) -> None: ...                      # 释放资源
    @abstractmethod
    async def health_check(self) -> bool: ...              # 健康检查
```

所有 I/O 方法均为 `async`,与上层 FastAPI / asyncio 事件循环一致。

## 三、开发一个策略插件

策略是**无状态计算单元**:输入(行情 + 持仓)→ 输出 `StrategySignal`,**不直接下单**。
信号由上层 `TraderEngine` 决策循环消费,可叠加 AI 引擎 / 风控规则后再执行。

### 3.1 最小示例

```python
# my_strategy.py
from __future__ import annotations
from typing import Any
from plugins.base import PluginMetadata, PluginType, StrategyPlugin
from ai.rules.base_strategy import BaseStrategy, StrategySignal


class MyMaCrossStrategy(StrategyPlugin, BaseStrategy):
    """双均线交叉策略示例。"""

    metadata = PluginMetadata(
        name="ma_cross",
        version="1.0.0",
        type=PluginType.strategy,
        description="双均线交叉(快线上穿/下穿慢线)",
        author="you",
        config_schema={
            "fast_period": {"type": "integer", "default": 10},
            "slow_period": {"type": "integer", "default": 30},
        },
    )

    async def initialize(self, config: dict[str, Any]) -> None:
        self._config = config
        self._fast = int(config.get("fast_period", 10))
        self._slow = int(config.get("slow_period", 30))

    async def start(self) -> None:
        self._set_state_running()  # 或直接调用基类状态流转

    async def stop(self) -> None:
        pass

    async def health_check(self) -> bool:
        return True

    async def generate_signal(self, market_data: Any, positions: Any) -> StrategySignal:
        # market_data: {"tickers": {...}, "klines": {symbol: {tf: [[ts,o,h,l,c,v], ...]}}}
        klines = self._get_klines(market_data)  # 复用 BaseStrategy 工具方法
        if len(klines) < self._slow:
            return StrategySignal(action="hold", symbol=self.symbol, reason="数据不足")

        closes = [k[4] for k in klines]
        fast_ma = sum(closes[-self._fast:]) / self._fast
        slow_ma = sum(closes[-self._slow:]) / self._slow

        if fast_ma > slow_ma:
            return StrategySignal(action="buy", symbol=self.symbol, reason="快线上穿慢线")
        if fast_ma < slow_ma:
            return StrategySignal(action="sell", symbol=self.symbol, reason="快线下穿慢线")
        return StrategySignal(action="hold", symbol=self.symbol, reason="均线粘合")
```

> `StrategySignal` 字段:`action`(buy/sell/hold/close)、`symbol`、`side`、`amount`、
> `price`、`take_profit`、`stop_loss`、`confidence`、`reason` 等,详见
> `backend/ai/rules/base_strategy.py`。

### 3.2 配置注入

交易员创建时,`trader.config` 中的策略参数会被注入插件 `initialize(config)`。
系统额外注入以下上下文键:

| 键 | 含义 |
|---|---|
| `symbol` | 交易员首个 symbol(策略可能需要) |
| `tenant_id` / `trader_id` / `exchange` | 交易员上下文(供 ai_adaptive 等策略回调决策引擎) |

### 3.3 多实例隔离

每个交易员加载**独立的策略插件实例**(`PluginManager.create_instance`),隔离策略内部状态
(如网格区间 / DCA 累计),互不干扰。

## 四、开发其他类型插件

### 4.1 风控规则(RiskRulePlugin)

```python
class MaxPositionRule(RiskRulePlugin):
    metadata = PluginMetadata(name="max_position", version="1.0.0",
                              type=PluginType.risk_rule, ...)

    async def check(self, order_request, positions, config) -> RiskCheckResult:
        max_count = config.get("max_positions", 10)
        if len(positions) >= max_count:
            return RiskCheckResult(passed=False, reason="持仓数已达上限",
                                    rule_name="max_position", severity="warning")
        return RiskCheckResult(passed=True)
```

多条规则串联执行,任一 `passed=False` 即拦截下单。

### 4.2 通知渠道(NotifierPlugin)

```python
class MyNotifier(NotifierPlugin):
    metadata = PluginMetadata(name="my_channel", version="1.0.0",
                              type=PluginType.notifier, ...)

    async def send(self, channel: str, message: str) -> bool:
        # channel 为渠道标识(如 "my_channel"),由插件自行解析
        ...
        return True
```

### 4.3 数据清洗器 / 指标 / 回测 / 优化器

| 基类 | 核心方法 | 返回 |
|---|---|---|
| `DataCleanerPlugin` | `clean(df)` | `CleanedData`(df + report + dropped) |
| `IndicatorPlugin` | `calculate(df, params)` | `dict[指标名 -> 值/序列]` |
| `BacktestEnginePlugin` | `run_backtest(strategy, data, config)` | `BacktestResult`(收益/夏普/回撤/明细/净值) |
| `OptimizerPlugin` | `optimize(strategy, param_space, objective)` | `OptResult`(最优参数/轨迹) |

指标插件为**纯计算无 I/O**,便于回测 / 实盘复用;命名遵循 `<lib>_<name>`(如 `ta_rsi`)避免冲突。

## 五、注册与加载

### 5.1 内置插件

在 `backend/plugins/registry.py` 的 `register_builtins(manager)` 中惰性导入并注册:

```python
def register_builtins(manager: PluginManager) -> None:
    from plugins.builtin.ccxt_connector import CCXTConnectorPlugin
    manager.register(CCXTConnectorPlugin)
    # ... 其他内置插件
```

- 惰性导入避免循环依赖与启动期开销。
- 容错:单个插件注册 / 加载失败不影响其他(`try/except` + 日志)。

### 5.2 外部插件(entry_points)

在插件包的 `pyproject.toml` 中声明 `cc.plugins` 入口点:

```toml
[project.entry-points."cc.plugins"]
my_strategy = "my_pkg.my_strategy:MyMaCrossStrategy"
```

`PluginManager.load_all()` 首次调用时扫描 entry_points 自动注册。

### 5.3 加载流程

`load_all()` 内部:

1. 首次调用注册内置插件 + 扫描 entry_points;
2. 按依赖关系(`metadata.dependencies`)做拓扑排序(Kahn 算法,有环按注册顺序兜底);
3. 依次实例化 → `initialize` → `start`(失败隔离);
4. 标记 `_loaded`,后续重复调用幂等(仅补载新增)。

## 六、热加载与目录监听

支持运行期更换插件实现,无需重启服务:

| 操作 | 方法 | 说明 |
|---|---|---|
| 热加载 | `hot_reload(plugin_path, config)` | 从 `.py` 文件路径动态导入并加载 |
| 热卸载 | `hot_unload(plugin_id)` | 停止 worker + 清理注册 + 移除 `sys.modules` |
| 重新加载 | `reload(name, config)` | 卸载旧实例再加载新类(配置刷新) |
| 目录监听 | `watch_plugin_dir(dirs)` | 后台线程监控 `plugins/builtin` / `plugins/external`,自动热加载新增/修改文件 |

- 监听优先用 `watchdog`,不可用时降级为定时轮询(比对文件 mtime)。
- 热加载失败时**隔离降级**(不抛出,仅记录 `_errors` 与日志),不影响核心系统。
- REST 接口:`POST /api/v1/plugins/hot-reload`、`DELETE /api/v1/plugins/{id}`。

## 七、依赖与配置

- **依赖排序**:在 `metadata.dependencies` 声明依赖的插件名,`PluginManager` 拓扑排序后先加载依赖;
  依赖缺失时跳过该依赖并告警(不阻断)。
- **配置 schema**:`metadata.config_schema` 为 JSON Schema,供管理界面渲染与运行期校验。
- **API**:通过 `GET /api/v1/plugins` 查询已加载插件(类型 / 状态 / 版本 / 加载错误)。

## 八、测试与发布

1. **本地热加载验证**:将插件 `.py` 放入 `backend/plugins/external/`,通过目录监听自动加载,
   或调用 `POST /api/v1/plugins/hot-reload` 手动加载,观察日志与 `GET /api/v1/plugins` 状态。
2. **回测验证**:策略插件先用 `POST /api/v1/backtest` 在历史 K 线上跑,确认绩效合理。
3. **testnet 验证**:全程真实数据,验证用交易所官方 testnet,非系统内部伪造撮合。
4. **打包发布**:作为独立 Python 包,在 `pyproject.toml` 声明 `cc.plugins` entry_points,
   `pip install` 后即可被自动发现注册。

## 九、相关文档

- [系统架构](./architecture.md)
- [策略开发指南](./strategy_development.md)
- [API 参考](./api.md)
- [用户指南](./user-guide.md)
- [部署指南](./deployment.md)
