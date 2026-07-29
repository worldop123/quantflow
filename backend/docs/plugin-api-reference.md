# QuantFlow 插件 API 参考

> 全部 hook 钩子、事件、上下文对象、数据类的完整签名手册。
> 与 [plugin-development.md](./plugin-development.md) 配套:开发指南讲"怎么做",本文档讲"接口是什么"。
> 所有签名以 `backend/plugins/base.py` 源码为准,本文档随版本同步。

## 目录

1. [核心枚举](#1-核心枚举)
2. [PluginMetadata 元数据](#2-pluginmetadata-元数据)
3. [PluginBase 基类](#3-pluginbase-基类)
4. [各类型插件基类](#4-各类型插件基类)
   - 4.1 [ConnectorPlugin](#41-connectorplugin)
   - 4.2 [StrategyPlugin](#42-strategyplugin)
   - 4.3 [AIEnginePlugin](#43-aiengineplugin)
   - 4.4 [RiskRulePlugin](#44-riskruleplugin)
   - 4.5 [DataSourcePlugin](#45-datasourceplugin)
   - 4.6 [NotifierPlugin](#46-notifierplugin)
   - 4.7 [DataCleanerPlugin](#47-datacleanerplugin)
   - 4.8 [IndicatorPlugin](#48-indicatorplugin)
   - 4.9 [BacktestEnginePlugin](#49-backtestengineplugin)
   - 4.10 [OptimizerPlugin](#410-optimizerplugin)
5. [结果数据类](#5-结果数据类)
6. [StrategySignal 与 BaseStrategy 辅助方法](#6-strategysignal-与-basestrategy-辅助方法)
7. [PluginManager API](#7-pluginmanager-api)
8. [PluginRegistry API](#8-pluginregistry-api)
9. [REST 路由](#9-rest-路由)
10. [market_data 上下文结构](#10-market_data-上下文结构)

---

## 1. 核心枚举

### PluginType

```python
class PluginType(str, enum.Enum):
    connector       = "connector"        # 交易所连接器
    strategy        = "strategy"         # 交易策略
    ai_engine       = "ai_engine"        # AI 决策引擎
    risk_rule       = "risk_rule"        # 风控规则
    data_source     = "data_source"      # 数据源
    notifier        = "notifier"         # 通知渠道
    data_cleaner    = "data_cleaner"     # 数据清洗器
    indicator       = "indicator"        # 技术指标计算器
    backtest_engine = "backtest_engine"  # 回测引擎
    optimizer       = "optimizer"        # 参数优化器
    theme           = "theme"            # 前端主题(无后端基类)
    ui_component    = "ui_component"     # 前端 UI 组件(无后端基类)
```

### PluginState

```python
class PluginState(str, enum.Enum):
    pending       = "pending"        # 注册未加载
    initializing  = "initializing"   # initialize 中
    running       = "running"        # 已启动,可调用
    stopped       = "stopped"        # 已停止
    error         = "error"          # 异常态(加载/运行失败)
```

状态流转:
```
pending → initializing → running → stopped
                       ↘ error
running → stopped (正常停止)
running → error   (运行期异常)
error   → initializing (reload 后重新初始化)
```

---

## 2. PluginMetadata 元数据

```python
@dataclass(frozen=True)
class PluginMetadata:
    # 必填
    name: str                    # 全系统唯一技术 id(如 "ema_crossover")
    version: str                 # 语义化版本(如 "0.1.0")
    type: PluginType             # 类型枚举

    # 可选(有默认值)
    description: str = ""        # 中文描述
    author: str = ""
    dependencies: list[str] = field(default_factory=list)
    config_schema: dict[str, Any] = field(default_factory=dict)
    ui_slots: list[str] = field(default_factory=list)        # 前端 UI 插槽(仅 ui_component)
    display_name: str = ""        # 中文展示名
    display_name_en: str = ""     # 英文展示名
    category: str = ""            # 分类(如"趋势"/"网格")
    ui_manifest: list[dict] = field(default_factory=list)    # 自定义 UI 视图声明
    package_info: dict = field(default_factory=dict)         # zip 包元信息
```

**`frozen=True`**:metadata 不可变,注册后不可修改。如需改配置,重新注册新实例。

---

## 3. PluginBase 基类

所有插件基类的根。子类必须实现以下 4 个抽象方法:

```python
class PluginBase(ABC):
    metadata: PluginMetadata  # 子类必须覆写为类属性

    def __init__(self) -> None:
        self._state: PluginState = PluginState.pending
        self._config: dict[str, Any] = {}

    # ---- 状态(只读属性) ----
    @property
    def state(self) -> PluginState: ...
    @property
    def name(self) -> str: ...        # = self.metadata.name

    def _set_state(self, state: PluginState) -> None:
        """受保护:子类在生命周期方法内部调用。"""

    # ---- 生命周期(子类必须实现) ----
    @abstractmethod
    async def initialize(self, config: dict[str, Any]) -> None:
        """初始化:注入配置、建立连接、加载资源。

        Args:
            config: 运行期配置(符合 metadata.config_schema)。
        """

    @abstractmethod
    async def start(self) -> None:
        """启动:进入 running 态,可被业务调用。"""

    @abstractmethod
    async def stop(self) -> None:
        """停止:释放资源,转为 stopped 态。"""

    @abstractmethod
    async def health_check(self) -> bool:
        """健康检查,返回插件是否可用。"""
```

---

## 4. 各类型插件基类

### 4.1 ConnectorPlugin

```python
class ConnectorPlugin(PluginBase):
    @abstractmethod
    async def get_adapter(
        self, tenant_id: Any, exchange: str, is_testnet: bool = False
    ) -> Any:
        """获取(或创建)指定租户 + 交易所的适配器实例。

        返回 ExchangeConnection(含 .adapter 属性),具体类型 Any 避免与
        execution 层强耦合。内置实现:CCXTConnectorPlugin。
        """

    @abstractmethod
    def supported_exchanges(self) -> list[str]:
        """返回支持的交易所 id 列表(如 ["binance", "okx", "bybit"])。"""

    @abstractmethod
    def supported_trade_types(self) -> list[str]:
        """返回支持的交易类型(["spot"] / ["spot", "futures"] / ["options"])。"""
```

### 4.2 StrategyPlugin

```python
class StrategyPlugin(PluginBase):
    @abstractmethod
    async def generate_signal(
        self,
        market_data: Any,    # dict[str, Any],结构见 §10
        positions: Any,      # list[Position],本地持仓记录
    ) -> StrategySignal:
        """根据行情与持仓生成交易信号。

        信号不直接下单,由上层 TraderEngine 决策循环消费。
        """

    @abstractmethod
    def get_config_schema(self) -> dict[str, Any]:
        """返回策略可调参数的 JSON Schema(覆盖 metadata.config_schema 中的策略参数)。"""
```

**推荐继承 `ai.rules.base_strategy.BaseStrategy`**,它会实现 `initialize`/`start`/`stop`/`health_check` 通用版本,子类只需覆写 `generate_signal` 与 `get_config_schema`,并可复用 15+ 内置技术指标(见 [§6](#6-strategysignal-与-basestrategy-辅助方法))。

### 4.3 AIEnginePlugin

```python
class AIEnginePlugin(PluginBase):
    @abstractmethod
    async def make_decision(self, context: Any) -> Decision:
        """基于上下文产出 AI 决策。

        Args:
            context: 决策上下文(策略信号 / 行情 / 持仓 / 账户余额 / 配置)。
                     具体结构由 AI 引擎实现约定。
        """

    @abstractmethod
    def get_supported_models(self) -> list[str]:
        """返回该引擎支持调用的模型列表(如 ["deepseek-v4-flash", "deepseek-v4-pro"])。"""
```

### 4.4 RiskRulePlugin

```python
class RiskRulePlugin(PluginBase):
    @abstractmethod
    async def check(
        self,
        order_request: Any,             # OrderRequest pydantic 模型
        positions: Any,                 # list[Position]
        config: dict[str, Any],         # 规则运行期配置(阈值等)
    ) -> RiskCheckResult:
        """对下单请求执行风控校验。

        多条规则串联执行,任一返回 passed=False 即拦截订单。
        """
```

### 4.5 DataSourcePlugin

```python
class DataSourcePlugin(PluginBase):
    @abstractmethod
    async def fetch_data(self, params: dict[str, Any]) -> dict[str, Any]:
        """按参数拉取数据,返回归一化字典。

        具体字段由子插件约定:
        - 行情:{"klines": [...], "ticker": {...}}
        - 链上:{"transfers": [...], "balance": ...}
        - 链下:{"news": [...], "sentiment": 0.5}
        """
```

### 4.6 NotifierPlugin

```python
class NotifierPlugin(PluginBase):
    @abstractmethod
    async def send(self, channel: str, message: str) -> bool:
        """向指定渠道发送消息,成功返回 True。

        Args:
            channel: 渠道标识(如 "feishu" / "telegram" / "email" / "webhook"),
                     由各 NotifierPlugin 自行解析;不识别的 channel 返回 False。
            message: 字符串。可为:
                - 纯文本 → 按文本消息推送;
                - JSON 含 {"card": <卡片dict>} → 按交互卡片推送;
                - JSON 含 {"event_type":..., "lang":..., "context":...} → 调模板渲染卡片。
        """
```

### 4.7 DataCleanerPlugin

```python
class DataCleanerPlugin(PluginBase):
    @abstractmethod
    async def clean(self, df: Any) -> CleanedData:
        """清洗输入数据,返回清洗结果。

        Args:
            df: pandas.DataFrame / list[dict] / list[Kline]。
        """
```

### 4.8 IndicatorPlugin

```python
class IndicatorPlugin(PluginBase):
    @abstractmethod
    async def calculate(
        self,
        df: Any,                       # K 线序列(DataFrame / list[dict] / list[Kline])
        params: dict[str, Any],        # 指标参数(如 {"rsi_period": 14})
    ) -> dict[str, Any]:
        """计算技术指标。

        Returns:
            指标字典,键名建议带前缀避免冲突(如 "ta_rsi" / "mylib_macd")。
            值可为单值或等长序列(预热期为 None)。
        """
```

### 4.9 BacktestEnginePlugin

```python
class BacktestEnginePlugin(PluginBase):
    @abstractmethod
    async def run_backtest(
        self,
        strategy: Any,                 # StrategyPlugin 实例 或 可调用对象
        data: Any,                     # K 线列表 / DataFrame
        config: dict[str, Any],        # 回测配置(初始资金 / 手续费 / 滑点等)
    ) -> BacktestResult:
        """在历史数据上回测策略。

        策略对象 ``strategy`` 约定:
        - 实现 ``async generate_signal(market_data, positions) -> StrategySignal``;
        - 或为同步可调用对象 ``f(klines, params) -> list[trade]``。
        """
```

### 4.10 OptimizerPlugin

```python
class OptimizerPlugin(PluginBase):
    @abstractmethod
    async def optimize(
        self,
        strategy: Any,                 # 策略对象(供 objective 回测用)
        param_space: list[dict[str, Any]],   # 参数空间
        objective: Any,                # 目标函数 f(params) -> dict|float
    ) -> OptResult:
        """在参数空间上搜索最优参数。

        参数空间 ``param_space`` 每项约定:
            {
                "name": "fast",        # 参数名
                "low": 5,              # 数值型下界
                "high": 50,           # 数值型上界
                "kind": "int",        # "int" / "float" / "categorical"
                "choices": [...],     # kind=categorical 时的候选值
            }
        """
```

---

## 5. 结果数据类

### Decision

```python
@dataclass
class Decision:
    action: str                    # buy / sell / hold / close
    symbol: str
    side: str                      # long / short / none
    amount: float = 0.0
    price: float | None = None
    take_profit: float | None = None
    stop_loss: float | None = None
    confidence: float = 0.0        # [0, 1]
    reason: str = ""
    model: str = ""                # 实际使用的模型名(如 deepseek-v4-flash)
    latency_ms: int = 0
    token_usage: int = 0
```

### RiskCheckResult

```python
@dataclass
class RiskCheckResult:
    passed: bool
    reason: str = ""               # passed=False 时必填
    rule_name: str = ""            # 命中的风控规则名
    severity: str = "info"         # info / warning / critical
    details: dict[str, Any] = field(default_factory=dict)
```

### CleanedData

```python
@dataclass
class CleanedData:
    df: Any                        # 清洗后的 DataFrame / list[dict]
    report: dict[str, Any] = field(default_factory=dict)   # 清洗统计
    dropped: list[Any] = field(default_factory=list)        # 被剔除的异常行
```

### BacktestResult

```python
@dataclass
class BacktestResult:
    total_return: float = 0.0       # 0.1 = 10%
    sharpe: float = 0.0             # 夏普比率(未年化)
    max_drawdown: float = 0.0       # 0.2 = 20%
    win_rate: float = 0.0           # [0, 1]
    trades: list[dict[str, Any]] = field(default_factory=list)   # 交易明细
    net_curve: list[float] = field(default_factory=list)         # 净值序列(初始 1.0)
    metrics: dict[str, float] = field(default_factory=dict)      # 扩展指标
```

### OptResult

```python
@dataclass
class OptResult:
    best_params: dict[str, Any] = field(default_factory=dict)
    best_score: float = 0.0
    best_metrics: dict[str, float] = field(default_factory=dict)
    history: list[float] = field(default_factory=list)   # 寻优轨迹(收敛曲线)
    iterations: int = 0
    detail: dict[str, Any] = field(default_factory=dict)  # 优化器私有字段
```

---

## 6. StrategySignal 与 BaseStrategy 辅助方法

### StrategySignal

```python
@dataclass
class StrategySignal:
    action: str                    # buy / sell / hold / close
    symbol: str
    side: str = "flat"             # long / short / flat(action=hold 时为 flat)
    amount: float = 0.0
    price: float | None = None     # 限价单价格;None 表示市价单
    take_profit: float | None = None
    stop_loss: float | None = None
    confidence: float = 0.0        # [0, 1]
    reason: str = ""               # 人类可读,落库审计
    source: str = ""               # 自动填充为 metadata.name
    extra: dict[str, Any] = field(default_factory=dict)   # 私有扩展字段

    def is_actionable(self) -> bool:
        """是否为可执行动作(hold 视为不可执行)。"""
```

### BaseStrategy 辅助方法

子类**不要**直接 `StrategySignal(...)`,应通过以下方法构造(自动填 `source`):

```python
# 持有信号
sig = self.hold_signal(symbol, reason="无触发条件")

# 可执行信号(自动 clamp confidence 到 [0, 1])
sig = self._make_signal(
    action="buy",
    symbol="BTC/USDT",
    side="long",
    amount=0.1,
    price=None,              # 市价
    take_profit=52000.0,
    stop_loss=48000.0,
    confidence=0.7,
    reason="EMA 金叉",
    extra={"fast": 12, "slow": 26},  # 私有扩展字段
)
```

### 行情数据访问辅助

```python
class BaseStrategy(StrategyPlugin):
    @staticmethod
    def _get_ticker(market_data: dict, symbol: str) -> dict | None: ...
    @staticmethod
    def _get_klines(market_data: dict, symbol: str, timeframe: str = "1m") -> list[list[float]]: ...
    @staticmethod
    def _get_last_price(market_data: dict, symbol: str) -> float | None: ...
```

### 仓位查询辅助

```python
    @staticmethod
    def _get_position(positions: list, symbol: str, exchange: str | None = None) -> Any | None:
        """从持仓列表中查找指定 symbol 的开仓持仓(status=open)。"""

    @staticmethod
    def _position_exposure_usd(positions: list) -> float:
        """计算所有开仓持仓的总敞口(USD,按 amount * entry_price 近似)。"""
```

### 内置技术指标(纯函数,无外部依赖)

```python
# 单值指标(返回 float | None)
BaseStrategy.sma(closes: list[float], period: int) -> float | None
BaseStrategy.ema(closes: list[float], period: int) -> float | None
BaseStrategy.rsi(closes: list[float], period: int = 14) -> float | None
BaseStrategy.atr(highs, lows, closes, period: int = 14) -> float | None

# 序列指标(返回等长 list,预热期为 None)
BaseStrategy.MACD(klines, fast=12, slow=26, signal=9) -> tuple[list, list, list]
    # → (macd_line, signal_line, histogram)
BaseStrategy.BOLL(klines, period=20, std_dev=2) -> tuple[list, list, list]
    # → (upper, middle, lower)
BaseStrategy.KDJ(klines, n=9) -> tuple[list, list, list]
    # → (K, D, J)
BaseStrategy.OBV(klines) -> list[float]
BaseStrategy.CCI(klines, period=20) -> list[float | None]
BaseStrategy.WilliamsR(klines, period=14) -> list[float | None]
BaseStrategy.Stochastic(klines, period=14) -> tuple[list, list]
    # → (K, D)
BaseStrategy.VWAP(klines) -> list[float | None]
BaseStrategy.ATR_percent(klines, period=14) -> list[float | None]
BaseStrategy.Ichimoku(klines) -> dict[str, list]
    # → {"tenkan", "kijun", "senkou_a", "senkou_b", "chikou"}

# 工具
BaseStrategy.closes_from_klines(klines) -> list[float]
    # 从 [[ts,o,h,l,c,v], ...] 提取收盘价
```

---

## 7. PluginManager API

```python
class PluginManager:
    # 单例
    @classmethod
    def get_instance(cls) -> PluginManager: ...
    @classmethod
    def reset_instance(cls) -> None: ...

    # 注册(类级别,不实例化)
    def register(self, plugin_class: type[PluginBase]) -> bool: ...

    # 加载
    async def load_all(self, configs: dict[str, dict] | None = None) -> None: ...

    # 查询
    def get_plugins(self, type: PluginType | None = None) -> list[PluginBase]: ...
    def get_plugin(self, name: str) -> PluginBase | None: ...
    def list_registered(self) -> list[str]: ...
    def get_registered_metadata(self) -> dict[str, PluginMetadata]: ...
    def load_error(self, name: str) -> str | None: ...
    def get_plugin_class(self, name: str) -> type[PluginBase] | None: ...

    # 多实例隔离
    async def create_instance(self, name: str, config: dict) -> PluginBase | None: ...

    # 卸载与热加载
    async def unload(self, name: str) -> bool: ...
    async def reload(self, name: str, config: dict | None = None) -> bool: ...
    async def hot_reload(self, plugin_path: str, config: dict | None = None) -> str | None: ...
    async def hot_reload_directory(self, plugin_dir: str, config: dict | None = None) -> str | None: ...
    async def hot_unload(self, plugin_id: str) -> bool: ...

    # 目录监听
    def watch_plugin_dir(
        self, plugin_dirs: list[str] | None = None, *, interval_sec: float = 5.0
    ) -> None: ...
    def stop_watching(self) -> None: ...

    # 全局生命周期
    async def stop_all(self) -> None: ...
```

**模块级便捷函数:**

```python
from plugins.manager import get_plugin_manager
mgr = get_plugin_manager()
```

---

## 8. PluginRegistry API

```python
class PluginRegistry:
    _instance: PluginRegistry | None = None

    @classmethod
    def get_instance(cls) -> PluginRegistry: ...
    @classmethod
    def reset_instance(cls) -> None: ...

    # 登记 / 注销
    def register_metadata(self, meta: PluginMetadata, source: str = "builtin") -> None: ...
    def unregister(self, plugin_id: str) -> bool: ...

    # 查询
    def list_plugins(self, plugin_type: PluginType | str | None = None) -> list[PluginMetadata]: ...
    def get_plugin_info(self, plugin_id: str) -> PluginMetadata | None: ...
    def get_source(self, plugin_id: str) -> str | None: ...
        # → "builtin" / "entry_point" / "hot_reload"
    def search_plugins(self, query: str) -> list[PluginMetadata]: ...
        # 匹配 name / description / author(大小写不敏感)
    def list_types(self) -> list[str]: ...
    def to_dict(self, meta: PluginMetadata) -> dict[str, Any]: ...
    def __len__(self) -> int: ...
```

**模块级便捷函数:**

```python
from plugins.registry import get_registry, register_builtins
registry = get_registry()
```

---

## 9. REST 路由

路由前缀 `/api/v1/plugins`,完整定义见 [plugins/routes.py](../plugins/routes.py)。

| 方法 | 路径 | 鉴权 | 用途 |
|---|---|---|---|
| GET | `/` | JWT | 列出全部插件(`?type=` 过滤 + `?page=&page_size=` 分页) |
| GET | `/types` | JWT | 列出全部插件类型(12 类) |
| GET | `/registry` | JWT | 插件注册表(`?type=` / `?q=` 搜索,市场浏览用) |
| GET | `/{name}` | JWT | 插件详情 |
| POST | `/reload` | tenant_admin | 热加载单文件(`{plugin_path}`) |
| POST | `/{name}/reload` | tenant_admin | 热重载(先 unload 再 load) |
| POST | `/{name}/enable` | tenant_admin | 启用(等价于 reload) |
| POST | `/{name}/disable` | tenant_admin | 禁用(等价于 unload) |
| DELETE | `/{name}` | tenant_admin | 卸载(hot_unload,清理注册 + 停止 worker) |

### 响应模型

```python
class PluginRead(BaseModel):
    name: str
    type: str
    version: str
    description: str = ""
    author: str = ""
    dependencies: list[str] = []
    config_schema: dict[str, Any] = {}
    ui_slots: list[str] = []
    state: str                    # running / stopped / error / pending / initializing / not_loaded
    enabled: bool                 # 是否已加载为共享实例
    error: str | None = None      # 加载错误信息
    installed: bool = False        # 当前租户是否已安装
    config: dict[str, Any] = {}   # 当前租户保存的运行配置
    installed_version: str | None = None
```

---

## 10. market_data 上下文结构

策略 `generate_signal(market_data, positions)` 收到的 `market_data` 约定为:

```python
market_data = {
    "tickers": {
        "BTC/USDT": {
            "symbol": "BTC/USDT",
            "last": 50000.0,
            "bid": 49999.5,
            "ask": 50000.5,
            "volume": 1234.56,
            "timestamp": 1719500000000,
        },
        # ... 多个 symbol
    },
    "klines": {
        "BTC/USDT": {
            "1m":  [[1719500000000, 49990, 50010, 49980, 50000, 12.3], ...],
            "5m":  [...],
            "1h":  [...],
            # key = timeframe,value = ccxt ohlcv 列表 [ts, o, h, l, c, v]
        },
    },
    "order_books": {
        "BTC/USDT": {
            "bids": [[49999.5, 0.5], ...],
            "asks": [[50000.5, 0.3], ...],
        },
    },
}
```

`positions` 是 list[`Position`],每个 `Position` 至少有这些属性(模型见 [common/models.py](../common/models.py)):

```python
class Position:
    id: str
    symbol: str
    exchange: str
    side: str               # long / short
    amount: float
    entry_price: float
    status: PositionStatus  # open / closed / pending
    # ... 其他字段
```

---

## 附录:版本与变更

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-07-27 | 1.0 | 初版:12 类插件 + 完整 hook 签名 + REST 路由 + market_data 结构 |
| 2026-07-26 | solo-017 | 新增 `ui_manifest` / `package_info` 元字段;zip 目录热加载 |
| 2026-07-26 | H13 | 新增热加载 AST 安全沙箱(禁止 import/eval/os.dangerous/dunder) |
| 2026-07-26 | solo-016 | 新增 8 个开源策略示例(`ai/rules/opensource/`) |
