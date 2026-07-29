# QuantFlow 插件开发指南

> 适用于 QuantFlow 后端 `plugins/` 子系统。本指南覆盖从快速上手到部署调试的全流程。
> API 钩子、事件、上下文对象的完整签名见同目录 [plugin-api-reference.md](./plugin-api-reference.md)。
> 3 个完整可运行示例见 `scripts/plugin-templates/`(可由 `scripts/pack-plugin-templates.py` 一键打包为 zip)。

## 目录

1. [设计理念](#1-设计理念)
2. [快速上手](#2-快速上手)
3. [插件类型](#3-插件类型)
4. [元数据与配置 Schema](#4-元数据与配置-schema)
5. [生命周期与状态机](#5-生命周期与状态机)
6. [插件加载机制](#6-插件加载机制)
7. [热加载与目录监听](#7-热加载与目录监听)
8. [H13 安全沙箱](#8-h13-安全沙箱)
9. [调试与日志](#9-调试与日志)
10. [部署与上传](#10-部署与上传)
11. [常见错误与最佳实践](#11-常见错误与最佳实践)
12. [进阶:多实例隔离](#12-进阶多实例隔离)

---

## 1. 设计理念

QuantFlow 插件总线遵循三条核心原则:

### 1.1 元数据先行

注册阶段仅保留**类与元数据**,不实例化。这样做的好处:

- 支持按需懒加载,减少启动开销;
- 便于按依赖关系拓扑排序;
- 前端"插件市场"页面可在不实例化的情况下浏览全部插件信息。

```python
# ❌ 不要在 metadata 中实例化或执行 I/O
metadata = PluginMetadata(name="my_strat", ...)

# ✅ metadata 是 frozen dataclass,只描述"是什么",不做任何事
class MyStrategy(BaseStrategy):
    metadata = PluginMetadata(
        name="my_strat",
        version="0.1.0",
        type=PluginType.strategy,
        description="...",
    )
```

### 1.2 生命周期显式

状态机由基类统一管理(`pending → initializing → running → stopped/error`),子类只关心业务逻辑。**不要**在子类里直接改 `_state`,应通过基类提供的 `_set_state()`(受保护方法,仅在生命周期方法内部调用)。

### 1.3 异步优先

所有 I/O 方法均为 `async`,与上层 FastAPI / asyncio 事件循环一致。CPU 密集计算可同步实现,但要避免长时间阻塞事件循环(超过 50ms 的计算应拆分或丢线程池)。

---

## 2. 快速上手

### 2.1 最小策略插件

```python
"""我的第一个策略插件:EMA 金叉买入、死叉卖出。"""
from __future__ import annotations
from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from plugins.base import PluginMetadata, PluginType


class EMACrossoverStrategy(BaseStrategy):
    """EMA(fast) 上穿 EMA(slow) 买入,下穿卖出。"""

    metadata = PluginMetadata(
        name="ema_crossover",                # 全系统唯一,技术 id
        version="0.1.0",
        type=PluginType.strategy,
        description="EMA 金叉/死叉策略",
        author="your_name",
        display_name="EMA 金叉",              # 前端下拉展示用
        display_name_en="EMA Crossover",
        category="趋势",
        config_schema={
            "type": "object",
            "properties": {
                "symbol":    {"type": "string",  "default": "BTC/USDT"},
                "timeframe": {"type": "string",  "default": "1h"},
                "fast":      {"type": "integer", "default": 12, "minimum": 2},
                "slow":      {"type": "integer", "default": 26, "minimum": 3},
                "amount":    {"type": "number",  "default": 0.0, "minimum": 0},
            },
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol = "BTC/USDT"
        self._timeframe = "1h"
        self._fast = 12
        self._slow = 26
        self._amount = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)            # 注入 self._config
        self._symbol = config.get("symbol", self._symbol)
        self._timeframe = config.get("timeframe", self._timeframe)
        self._fast = int(config.get("fast", 12))
        self._slow = int(config.get("slow", 26))
        self._amount = float(config.get("amount", 0.0))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        if len(klines) < self._slow + 1:
            return self.hold_signal(self._symbol, "K 线数据不足")

        closes = self.closes_from_klines(klines)
        fast = self.ema(closes[:-1], self._fast)
        slow = self.ema(closes[:-1], self._slow)
        if fast is None or slow is None:
            return self.hold_signal(self._symbol, "指标计算中")

        price = self._get_last_price(market_data, self._symbol) or closes[-1]
        pos = self._get_position(positions, self._symbol)
        has_long = pos is not None and getattr(pos, "side", None) == "long"

        if fast > slow and not has_long:
            return self._make_signal(
                action="buy", symbol=self._symbol, side="long",
                amount=self._amount, confidence=0.6,
                reason=f"EMA{self._fast}={fast:.2f} 上穿 EMA{self._slow}={slow:.2f}",
            )
        if fast < slow and has_long:
            return self._make_signal(
                action="sell", symbol=self._symbol, side="long",
                amount=self._amount, confidence=0.6,
                reason=f"EMA{self._fast}={fast:.2f} 下穿 EMA{self._slow}={slow:.2f}",
            )
        return self.hold_signal(self._symbol, "无金叉/死叉")
```

### 2.2 把插件放入系统

3 种方式,任选其一:

| 方式 | 适用场景 | 是否需要重启 |
|---|---|---|
| **内置插件** | 随发行版一起分发的官方插件 | 是(改代码后需重启容器) |
| **entry_points** | 通过 pip 安装的第三方包 | 是(首次安装) |
| **热加载** | 用户上传 .py / .zip 文件,运行时加载 | **否**(REST API 触发) |

#### 内置插件

把文件放到 `backend/plugins/builtin/` 或 `backend/ai/rules/`,然后在 `backend/plugins/registry.py` 的 `_BUILTIN_PLUGINS` 列表追加一项:

```python
_BUILTIN_PLUGINS: list[tuple[str, str]] = [
    # ...
    ("ai.rules.ema_crossover", "EMACrossoverStrategy"),  # ← 新增
]
```

#### entry_points(第三方包)

在你的 `pyproject.toml` 声明:

```toml
[project.entry-points."cc.plugins"]
my_strat = "my_pkg.strategy:EMACrossoverStrategy"
```

`pip install` 后,`PluginManager.load_all()` 会自动扫描注册。

#### 热加载(REST API)

```bash
# 单文件
curl -X POST http://localhost:8000/api/v1/plugins/reload \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"plugin_path": "/app/plugins/external/ema_crossover.py"}'

# zip 包(通过前端 /admin/plugins 页面上传,或直接调用 upload 路由)
# 后端会解压到临时目录,调用 hot_reload_directory()
```

---

## 3. 插件类型

`PluginType` 枚举共 12 类(详见 [base.py](../plugins/base.py)):

| 类型 | 基类 | 输入 | 输出 | 典型实现 |
|---|---|---|---|---|
| `connector` | `ConnectorPlugin` | 租户+交易所 | 适配器实例 | `CCXTConnectorPlugin` |
| `strategy` | `StrategyPlugin` | 行情+持仓 | `StrategySignal` | `MeanReversionStrategy` |
| `ai_engine` | `AIEnginePlugin` | 决策上下文 | `Decision` | `TradingAgentsPlugin` |
| `risk_rule` | `RiskRulePlugin` | 订单+持仓 | `RiskCheckResult` | (示例:`max_position_risk_rule`) |
| `data_source` | `DataSourcePlugin` | 拉取参数 | 归一化 dict | `MarketDataSourcePlugin` |
| `notifier` | `NotifierPlugin` | 渠道+消息 | bool | `FeishuNotifierPlugin` |
| `data_cleaner` | `DataCleanerPlugin` | DataFrame | `CleanedData` | `PanderaCleanerPlugin` |
| `indicator` | `IndicatorPlugin` | K线+参数 | 指标 dict | `TAIndicatorPlugin` |
| `backtest_engine` | `BacktestEnginePlugin` | 策略+数据+配置 | `BacktestResult` | `SimpleBacktestPlugin` |
| `optimizer` | `OptimizerPlugin` | 策略+参数空间+目标 | `OptResult` | `GAOptimizerAdapterPlugin` |
| `theme` | (无后端基类) | — | — | 前端插件,后端仅占位 |
| `ui_component` | (无后端基类) | — | — | 前端插件,后端仅占位 |

**选择指南:**

- 产出**买卖信号** → `strategy`(继承 `BaseStrategy` 可复用 SMA/EMA/RSI/MACD 等指标);
- **校验下单请求** → `risk_rule`;
- **拉取外部数据**(新闻/链上/链下) → `data_source`;
- **发送通知** → `notifier`;
- **清洗行情数据** → `data_cleaner`;
- **计算自定义指标** → `indicator`(注意命名 `<lib>_<name>` 避免冲突);
- **接入新回测框架** → `backtest_engine`;
- **接入新优化器**(GA/贝叶斯/网格) → `optimizer`。

---

## 4. 元数据与配置 Schema

### 4.1 PluginMetadata 字段

```python
@dataclass(frozen=True)
class PluginMetadata:
    name: str                    # 全系统唯一技术 id(如 "ema_crossover")
    version: str                 # 语义化版本(如 "0.1.0")
    type: PluginType             # 类型枚举
    description: str = ""        # 中文描述
    author: str = ""
    dependencies: list[str] = [] # 依赖的其他插件名(拓扑排序用)
    config_schema: dict = {}     # JSON Schema,前端据此渲染配置表单
    ui_slots: list[str] = []     # 前端 UI 扩展点(仅 ui_component 类型用)
    display_name: str = ""       # 中文展示名(前端下拉优先显示)
    display_name_en: str = ""    # 英文展示名
    category: str = ""           # 分类(如 "趋势"/"网格"/"套利")
    ui_manifest: list[dict] = [] # 自定义 UI 视图声明(详见 4.3)
    package_info: dict = {}      # zip 包元信息(上传时填)
```

### 4.2 config_schema 示例

config_schema 是 [JSON Schema Draft 7](https://json-schema.org/) 子集,前端会渲染为表单:

```python
config_schema = {
    "type": "object",
    "properties": {
        "symbol":    {"type": "string",  "title": "交易对", "default": "BTC/USDT"},
        "timeframe": {"type": "string",  "title": "K 线周期",
                       "enum": ["1m", "5m", "15m", "1h", "4h", "1d"],
                       "default": "1h"},
        "window":    {"type": "integer", "title": "均线周期",
                       "minimum": 5, "maximum": 200, "default": 20},
        "num_std":   {"type": "number",  "title": "标准差倍数",
                       "minimum": 0.5, "maximum": 4.0, "default": 2.0},
        "enabled":   {"type": "boolean", "title": "启用", "default": True},
    },
    "required": ["symbol", "timeframe"],
}
```

支持的字段类型:`string` / `integer` / `number` / `boolean` / `array` / `object`。
约束关键字:`minimum` / `maximum` / `minLength` / `maxLength` / `enum` / `default` / `title` / `description`。

### 4.3 ui_manifest:声明自定义 UI 视图

`solo-017` 引入。允许插件声明非配置表单的 UI(信号列表、统计图表、监控面板),前端 `PluginUIRenderer` 据此渲染。

```python
ui_manifest = [
    {
        "name": "signals",                # 视图技术 id(唯一)
        "title": "信号列表",
        "type": "table",                  # table / chart / metrics / markdown / iframe
        "slot": "tab",                   # 挂载位置:tab / dashboard_widget / settings_tab / sidebar
        "data_endpoint": "/api/v1/plugins/ema_crossover/signals",
        "refresh_sec": 10,
        "columns": [
            {"key": "ts",     "title": "时间"},
            {"key": "action", "title": "动作"},
            {"key": "price",  "title": "价格", "format": "price"},
        ],
    },
    {
        "name": "pnl_chart",
        "title": "收益曲线",
        "type": "chart",
        "chart_type": "line",
        "data_endpoint": "/api/v1/plugins/ema_crossover/pnl",
        "refresh_sec": 30,
    },
]
```

**安全说明**:`ui_manifest` 仅声明 UI 元数据,前端用**通用渲染器**按声明渲染,插件**不**直接提供 JS bundle,避免 XSS 风险。`type=custom/iframe` 暂不支持。

---

## 5. 生命周期与状态机

### 5.1 状态机

```
pending -> initializing -> running -> stopped
                          \-> error
running -> stopped    (正常停止)
running -> error      (运行期异常)
error   -> initializing (reload 后重新初始化)
```

### 5.2 必须实现的 4 个方法

```python
class PluginBase(ABC):
    @abstractmethod
    async def initialize(self, config: dict[str, Any]) -> None:
        """初始化:注入配置、建立连接、加载资源。"""

    @abstractmethod
    async def start(self) -> None:
        """启动:进入 running 态,可被业务调用。"""

    @abstractmethod
    async def stop(self) -> None:
        """停止:释放资源,转为 stopped 态。"""

    @abstractmethod
    async def health_check(self) -> bool:
        """健康检查,返回是否可用。"""
```

### 5.3 BaseStrategy 的通用实现

继承 `BaseStrategy` 可省去重复实现生命周期方法,只需覆写 `generate_signal` 与 `get_config_schema`:

```python
class BaseStrategy(StrategyPlugin):
    async def initialize(self, config): self._config = dict(config)
    async def start(self):               self._set_state(PluginState.running)
    async def stop(self):               self._set_state(PluginState.stopped)
    async def health_check(self):       return self._state == PluginState.running
```

如果策略需要建立 WebSocket 连接或预加载模型,覆写 `initialize` 但记得**先调用** `await super().initialize(config)` 注入配置。

---

## 6. 插件加载机制

### 6.1 load_all 流程

`PluginManager.load_all()` 启动时执行:

1. **注册内置插件**(`registry.register_builtins`);
2. **扫描 entry_points**(第三方包);
3. **拓扑排序**(按 `dependencies` 字段,Kahn 算法);
4. **依次实例化 → initialize → start**(单个失败隔离,不影响其他)。

### 6.2 容错原则

- 单个插件初始化/启动失败 → 记录到 `_errors[name]`,继续加载其他;
- 依赖缺失 → 跳过依赖并告警(不抛出);
- 检测到依赖环 → 剩余节点按注册顺序追加(尽力加载)。

### 6.3 查询接口

```python
from plugins.manager import get_plugin_manager

mgr = get_plugin_manager()
all_plugins = mgr.get_plugins()                       # 全部已加载实例
strategies = mgr.get_plugins(PluginType.strategy)     # 按类型过滤
my_strat = mgr.get_plugin("ema_crossover")            # 按名获取
err = mgr.load_error("ema_crossover")                  # 加载错误信息
```

---

## 7. 热加载与目录监听

### 7.1 单文件热加载

```python
name = await mgr.hot_reload("/app/plugins/external/my_strat.py", config={})
# 返回插件名(成功)或 None(失败,详见 _errors)
```

流程:
1. AST 安全预检(见 [§8](#8-h13-安全沙箱));
2. `importlib.util.spec_from_file_location` 加载模块;
3. 扫描模块中所有 `PluginBase` 子类,取首个有 `metadata` 的;
4. 卸载旧实例(若同名已加载)→ 重新实例化 → initialize → start。

### 7.2 目录(zip 包)热加载

```python
name = await mgr.hot_reload_directory("/tmp/unzipped/my_plugin_pkg/", config={})
```

与单文件模式的区别:目录内所有 `.py` 都被加载,主模块的相对 import(`from utils import helper`)通过 `sys.path.insert(0, dir)` 实现。`hot_unload` 会一并清理所有辅助模块 + 移除 `sys.path` 项。

### 7.3 目录监听(自动热加载)

```python
mgr.watch_plugin_dir(plugin_dirs=["plugins/external"], interval_sec=5.0)
```

优先用 `watchdog`,不可用时降级为 5 秒轮询(比对 mtime)。新增/修改 `.py` 文件自动触发热加载,通过 `asyncio.run_coroutine_threadsafe` 提交到主事件循环。

---

## 8. H13 安全沙箱

热加载插件在执行前会经过 AST 预检,**以下模式会被拦截**:

| 模式 | 示例 | 原因 |
|---|---|---|
| 危险模块导入 | `import subprocess` / `from ctypes import *` / `import pickle` | 可执行任意命令/加载原生库/反序列化 RCE |
| 危险内置函数 | `eval(...)` / `exec(...)` / `compile(...)` / `__import__(...)` | 执行任意代码 |
| os 危险函数 | `os.system(...)` / `os.popen(...)` / `os.exec*` / `os.spawn*` / `os.remove` | 命令执行/文件破坏 |
| 逃逸 dunder | `obj.__subclasses__` / `obj.__globals__` / `obj.__code__` | 逃逸 Python 沙箱 |

完整禁止清单见 `plugins/manager.py` 的 `_FORBIDDEN_IMPORTS` / `_FORBIDDEN_BUILTINS` / `_FORBIDDEN_OS_FUNCS` / `_FORBIDDEN_DUNDERS`。

**正确做法:**

```python
# ✅ 用官方 SDK / httpx 访问外部资源
import httpx
async with httpx.AsyncClient() as client:
    resp = await client.get("https://api.example.com/data")

# ✅ 用 logging 而非 print
import logging
logger = logging.getLogger(__name__)
logger.info("strategy tick done")
```

**错误做法(会被拦截):**

```python
# ❌ 调用系统命令
import subprocess
subprocess.run(["curl", "http://evil.com"])

# ❌ 反序列化任意数据
import pickle
obj = pickle.loads(user_input)

# ❌ eval 用户输入
result = eval(config["expr"])
```

---

## 9. 调试与日志

### 9.1 日志规范

每个插件模块顶部获取 logger:

```python
import logging
logger = logging.getLogger(__name__)  # 模块名自动含插件路径,便于过滤

logger.info("策略已启动,参数: %s", self._config)
logger.warning("K 线数据不足,跳过本次信号生成")
logger.exception("下单失败")  # 自动带 traceback
```

**禁忌**:`print()` 输出会被 Docker 日志驱动捕获但无层级、无时间戳,污染日志。一律用 `logging`。

### 9.2 通过 API 查询加载状态

```bash
# 列出全部插件(含加载错误)
curl http://localhost:8000/api/v1/plugins?type=strategy

# 查看某个插件详情
curl http://localhost:8000/api/v1/plugins/ema_crossover

# 热重载(改完代码后)
curl -X POST http://localhost:8000/api/v1/plugins/ema_crossover/reload \
  -H "Authorization: Bearer <token>"
```

`state` 字段含义:`pending` / `initializing` / `running` / `stopped` / `error` / `not_loaded`。

### 9.3 单元测试模板

```python
import pytest
from plugins.base import PluginState

@pytest.mark.asyncio
async def test_ema_strategy_generates_buy_signal():
    from ai.rules.ema_crossover import EMACrossoverStrategy

    strat = EMACrossoverStrategy()
    await strat.initialize({"symbol": "BTC/USDT", "fast": 5, "slow": 15, "amount": 0.1})
    await strat.start()

    assert strat.state == PluginState.running

    # 构造 market_data:模拟金叉场景(fast > slow)
    market_data = {
        "tickers": {"BTC/USDT": {"last": 50000.0}},
        "klines": {"BTC/USDT": {"1h": _build_klines_with_golden_cross()}},
    }
    signal = await strat.generate_signal(market_data, positions=[])
    assert signal.action == "buy"
    assert signal.symbol == "BTC/USDT"

    await strat.stop()
    assert strat.state == PluginState.stopped
```

---

## 10. 部署与上传

### 10.1 zip 包结构

```
my_strategy_plugin.zip
├── main.py            # 入口模块(必须含一个 PluginBase 子类 + metadata)
├── utils.py           # 辅助模块(可选)
├── indicators.py      # 其他辅助模块(可选)
├── README.md          # 文档(可选,展示在前端插件详情页)
└── config.example.json# 配置示例(可选)
```

**入口模块识别规则**:扫描所有 `.py`,取**首个**含 `metadata` 的 `PluginBase` 子类。建议命名为 `main.py` 避免歧义。

### 10.2 打包脚本

`scripts/pack-plugin-templates.py` 可一键把 `scripts/plugin-templates/<name>/` 打包为 `backend/plugins/external/<name>.zip`:

```bash
cd c:\Users\xloin\Music\cc
python scripts\pack-plugin-templates.py --all
# 或单个:
python scripts\pack-plugin-templates.py --name ema_crossover_strategy
```

### 10.3 上传路由

通过前端 `/admin/plugins` 页面上传 zip,后端路由 `POST /api/v1/plugins/upload` 会:

1. 校验 zip 大小(<5MB)与结构;
2. 解压到 `backend/plugins/external/<plugin_name>/`;
3. 调用 `hot_reload_directory()` 加载;
4. 写入 `PluginSubmission` 表(状态 `approved` / `pending`,由租户配置决定)。

---

## 11. 常见错误与最佳实践

### 11.1 错误对照表

| 现象 | 可能原因 | 解决方案 |
|---|---|---|
| `state=error`, `error="初始化失败"` | `initialize` 抛异常 | 查日志 traceback;通常是配置缺失或外部资源不可达 |
| `state=not_loaded` | 类未注册 | 检查 `_BUILTIN_PLUGINS` 或 entry_points 配置 |
| 热加载返回 None, error="H13 沙箱拦截" | 源码含危险模式 | 改用 httpx/logging 等安全替代(见 [§8](#8-h13-安全沙箱)) |
| 热加载返回 None, error="未找到 PluginBase 子类" | 模块未定义 metadata 类 | 确认类继承 `PluginBase` 并有 `metadata` 类属性 |
| 配置不生效 | `initialize` 未读 `config` 参数 | 检查是否调用了 `super().initialize(config)` |
| 信号 `source` 字段为空 | 直接构造 `StrategySignal` 而非用 `_make_signal` | 改用 `self._make_signal(...)` 自动填充 source |

### 11.2 最佳实践

1. **纯函数化策略**:策略只读 `market_data` + `positions`,不直接下单。信号由上层 `TraderEngine` 决策循环消费。这样策略可回测、可重放。
2. **配置注入而非全局**:用 `self._config` 读取参数,不要直接 `from common.config import settings`(除非是真正全局的,如默认时区)。
3. **避免阻塞事件循环**:CPU 密集计算(>50ms)用 `asyncio.to_thread(...)` 丢线程池;长 I/O 用 `httpx.AsyncClient` 异步客户端。
4. **资源释放**:`stop()` 中关闭所有连接/文件句柄/订阅。失败要捕获,避免影响其他插件 `stop`。
5. **指标命名**:`<lib>_<name>`(如 `ta_rsi` / `ta_macd`),避免与内置指标冲突。
6. **依赖声明**:`dependencies=["market_data_source"]` 用于拓扑排序。缺失依赖**不会**阻断加载,但会告警。

---

## 12. 进阶:多实例隔离

某些场景需要每个交易员独立策略实例(隔离内部状态),而非共享单例:

```python
# 默认 get_plugin 返回共享单例(同一插件全系统一份)
shared = mgr.get_plugin("ema_crossover")

# create_instance 每次创建全新实例(独立 _config / 状态)
independent = await mgr.create_instance("ema_crossover", config={
    "symbol": "ETH/USDT",
    "fast": 5,
    "slow": 15,
})
# 注意:独立实例不归 PluginManager 管理,需调用方自行 stop()
```

`TraderEngine` 为每个交易员创建独立策略实例,确保多个交易员跑同一策略但参数/状态不串扰。

---

## 附录:参考资源

- [plugin-api-reference.md](./plugin-api-reference.md):全部 hook / 事件 / 上下文对象签名
- [plugins/base.py](../plugins/base.py):基类与数据类源码
- [plugins/manager.py](../plugins/manager.py):PluginManager 源码
- [plugins/registry.py](../plugins/registry.py):PluginRegistry 与内置插件清单
- [ai/rules/base_strategy.py](../ai/rules/base_strategy.py):策略基类与 15+ 内置技术指标
- [scripts/plugin-templates/](../../scripts/plugin-templates/):3 个完整可运行示例源码
- [scripts/pack-plugin-templates.py](../../scripts/pack-plugin-templates.py):zip 打包脚本
