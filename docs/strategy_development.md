# 策略开发指南(Strategy Development)

> Crypto AI Trading SaaS 策略插件开发手册(接口与示例均来自 `backend/plugins/base.py` 与 `backend/ai/rules/` 真实代码)

## 一、策略插件定位

策略是**无状态计算单元**:输入(行情 + 持仓)→ 输出(`StrategySignal` 信号),**不直接下单**。
信号由上层 `TraderEngine` 消费,可叠加 AI 引擎决策与风控校验后再执行。这样策略可纯函数化、可回测。

```
行情(market_data) ┐
                  ├─→ StrategyPlugin.generate_signal() ─→ StrategySignal
持仓(positions)   ┘                                            │
                                                              ▼
                                          TraderEngine → AI 引擎(可选)→ 风控 → 下单
```

## 二、核心接口(`plugins/base.py`)

### 2.1 StrategyPlugin 抽象基类

所有策略插件继承 `StrategyPlugin`(→ `PluginBase`),需实现:

| 方法 | 说明 |
|---|---|
| `async initialize(config: dict)` | 注入策略参数,建立资源(基类 `BaseStrategy` 已提供通用实现) |
| `async start()` | 进入运行态 |
| `async stop()` | 停止、释放资源 |
| `async health_check() -> bool` | 健康检查 |
| `async generate_signal(market_data, positions) -> StrategySignal` | **核心**:产出交易信号 |
| `get_config_schema() -> dict` | 策略可调参数 JSON Schema(覆盖 `metadata.config_schema`) |
| 类属性 `metadata: PluginMetadata` | 插件元信息(name/version/type/description/config_schema) |

### 2.2 StrategySignal 数据类(`ai/rules/base_strategy.py`)

```python
@dataclass
class StrategySignal:
    action: str            # buy / sell / hold / close
    symbol: str            # ccxt 统一符号,如 "BTC/USDT"
    side: str = "flat"     # long / short / flat(hold 时为 flat)
    amount: float = 0.0    # 下单数量(基础币种);hold 时为 0
    price: float | None    # 限价单价格;None 表示市价单
    take_profit: float | None
    stop_loss: float | None
    confidence: float = 0.0  # [0,1],供 AI / 风控加权参考
    reason: str = ""         # 人类可读,落库审计
    source: str = ""         # 自动填充为插件 metadata.name
    extra: dict = {}         # 策略私有扩展字段

    def is_actionable(self) -> bool: ...  # hold 或 amount=0 时返回 False
```

## 三、开发一个新策略(以网格为蓝本)

推荐继承 `BaseStrategy`(`ai/rules/base_strategy.py`),它提供通用生命周期实现、信号构造辅助
与技术指标,子类通常只需覆写 `generate_signal` 与 `get_config_schema`。

### 3.1 最小骨架

```python
# backend/ai/rules/my_strategy.py
from __future__ import annotations
from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from plugins.base import PluginMetadata, PluginType


class MyStrategyPlugin(BaseStrategy):
    """我的策略:一句话描述触发逻辑。"""

    metadata = PluginMetadata(
        name="my_strategy",            # 全系统唯一
        version="0.1.0",
        type=PluginType.strategy,
        description="示例策略",
        author="you",
        dependencies=[],                # 依赖的其他插件名(拓扑排序先加载)
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "threshold": {"type": "number", "default": 0.01},
            },
            "required": ["symbol"],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)      # 注入 self._config
        self._symbol = config["symbol"]

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        price = self._get_last_price(market_data, self._symbol)
        if price is None:
            return self.hold_signal(self._symbol, "无最新价")

        # ... 你的信号逻辑 ...
        return self._make_signal(
            action="buy",
            symbol=self._symbol,
            side="long",
            amount=0.01,
            confidence=0.7,
            reason="触发买入条件",
        )
```

### 3.2 注册插件

在 `backend/plugins/registry.py` 的 `register_builtins` 中追加一行惰性注册:

```python
_safe_register(manager, "ai.rules.my_strategy", "MyStrategyPlugin")
```

外部插件也可通过 `cc.plugins` entry_points 注册,无需改内置代码。注册后,用户在交易员配置
UI 中即可选择该策略。

### 3.3 行情数据约定(`market_data`)

`TraderEngine` 组装的 `market_data` 结构:

```python
{
    "tickers":     {"BTC/USDT": {<Ticker dict>}, ...},
    "klines":      {"BTC/USDT": {"1m": [[ts,o,h,l,c,v], ...], "5m": [...]}, ...},
    "order_books": {"BTC/USDT": {<OrderBook dict>}, ...},
}
```

基类提供访问辅助(见 `BaseStrategy`):
- `_get_ticker(market_data, symbol)` / `_get_klines(market_data, symbol, timeframe="1m")`
- `_get_last_price(market_data, symbol)`(优先 `ticker.last`,否则 bid/ask 中点)
- `_get_position(positions, symbol, exchange=None)`(查开仓持仓)
- `_position_exposure_usd(positions)`(总敞口)

## 四、内置技术指标(`BaseStrategy` 静态方法)

纯函数实现,无外部依赖,策略与回测共用,保证信号一致:

| 指标 | 方法 | 说明 |
|---|---|---|
| SMA / EMA | `sma(closes, period)` / `ema(closes, period)` | 单值 |
| RSI | `rsi(closes, period=14)` | Wilder 平滑,[0,100] |
| ATR | `atr(highs, lows, closes, period=14)` | Wilder 平滑 |
| ATR% | `ATR_percent(klines, period=14)` | 波动率序列 |
| MACD | `MACD(klines, fast=12, slow=26, signal=9)` | 返回 (macd, signal, hist) 序列 |
| 布林带 | `BOLL(klines, period=20, std_dev=2)` | 返回 (upper, middle, lower) |
| KDJ | `KDJ(klines, n=9)` | 返回 (K, D, J) |
| OBV | `OBV(klines)` | 能量潮序列 |
| CCI | `CCI(klines, period=20)` | 商品通道 |
| 威廉 %R | `WilliamsR(klines, period=14)` | [-100, 0] |
| 随机指标 | `Stochastic(klines, period=14)` | 返回 (K, D) |
| VWAP | `VWAP(klines)` | 累计成交量加权均价 |
| 一目均衡 | `Ichimoku(klines)` | 返回 dict(tenkan/kijun/senkou_a/senkou_b/chikou) |
| 收盘价提取 | `closes_from_klines(klines)` | `[ts,o,h,l,c,v]` → closes |

> 序列型指标接收 `list[Kline]` 或 `list[dict]`(兼容 pydantic 模型与 dict),返回等长序列,
> 预热期(数据不足)位置为 `None`。`_extract_ohlcv` 统一提取 OHLCV。

## 五、内置策略参考

| 策略 | 文件 | 适用行情 | 要点 |
|---|---|---|---|
| 网格 | `ai/rules/grid_strategy.py` | 震荡 | 区间等分,下穿买 / 上穿卖;超出范围不操作 |
| 定投(DCA) | `ai/rules/dca_strategy.py` | 长期 | 定期定额买入 |
| 趋势 | `ai/rules/trend_strategy.py` | 单边 | 跟随趋势信号 |
| 套利 | `ai/rules/arbitrage_strategy.py` | 跨所价差 | 同币种跨所价差锁定(非搬砖,资金留场内) |

网格策略要点(来自 `grid_strategy.py`):
- `initialize` 时按 `lower/upper/grid_count` 预计算网格线;
- 每次决策按最新价定位网格区间,与上次区间对比判定穿越方向;
- 上穿 → 卖出 `per_grid_amount * moved`;下穿 → 买入;
- 单边行情超出范围时停止操作(避免持续加仓);状态保存在实例内存,
  多交易员由 `TraderEngine` 加载独立实例天然隔离。

## 六、回测(Backtesting)

- 历史行情来自 TimescaleDB `kline_records` hypertable(真实交易所数据,非 mock)。
- 回测在历史真实行情上模拟运行策略,输出:收益 / 回撤 / 夏普 / 胜率。
- 策略为纯函数(`generate_signal`),回测与实盘共用同一套信号逻辑,保证一致性。
- 进化路径(M5):walk-forward 回测 + 蒙特卡洛验证 + 灰度替换,避免过拟合。

## 七、上线流程(Go-live)

全程真实数据,验证用交易所官方 testnet,非系统内部伪造撮合。

```
1. 策略开发(继承 BaseStrategy,实现 generate_signal)
   ↓
2. 单元测试(技术指标 / 信号逻辑,纯函数可测)
   ↓
3. 历史回测(TimescaleDB 真实 K 线,看收益/回撤/夏普)
   ↓
4. 交易所官方 testnet 验证(Binance Testnet / OKX Demo / Bybit/Deribit Testnet)
   - 真实 testnet API 下单 / 持仓 / 盈亏,执行逻辑与实盘完全一致
   - AI 交易员 → testnet 真实下单 → 真实回报 → 前端展示 全链路打通
   ↓
5. 小仓位灰度实盘(风控熔断 + 单仓限额保护)
   ↓
6. 全量实盘(supervisor 自愈 + 订单对账 + 幽灵持仓巡检兜底)
```

- 风控门是硬约束:策略信号须过 `risk/engine`(敞口 / 回撤 / 杠杆 / 白名单)才下单,
  LLM 幻觉或策略异常不会绕过风控。
- 止盈止损优先用交易所原生条件单(`risk/conditional_orders.py`),由交易所触发,
  不依赖本地轮询;交易所不支持时降级本地监控并明确标注。

## 八、策略市场(Strategy Market)

模块位于 `backend/strategy_market/`(模型 / 服务 / 路由,前缀 `/api/v1/market`):

- **上架**:用户将自己的策略上架,声明参数 schema 与历史绩效(基于真实回测数据)。
- **订阅 / 分润**:其他租户可订阅上架策略,分润机制按订阅或绩效分成。
- **绩效透明**:历史收益 / 回撤 / 夏普 / 胜率透明可查,避免黑箱。
- **灰度**:订阅后策略在租户独立 worker 运行,资源隔离互不干扰。

> 策略市场路由的启用需在 `main.py` 挂载 `strategy_market_router`(当前为预留模块)。

## 九、AI 引擎与策略的关系(可选叠加)

策略产出 `StrategySignal` 后,`TraderEngine` 可选择将其交给 `AIEnginePlugin`
(如 `TradingAgentsPlugin`,DeepSeek 多智能体)做最终决策:

- 策略 = 信号生成器(规则 / 量化);
- AI 引擎 = 决策增强(多空辩论 / 风险研判 / 仓位优化),产出 `Decision`;
- 风控 = 硬约束(不可绕过);
- 三者解耦:可只跑策略、只跑 AI、或策略 + AI 叠加。

新增 AI 引擎:实现 `AIEnginePlugin.make_decision(context) -> Decision` 并注册
(参考 `ai/agents/trading_agents_plugin.py`)。

## 十、开发清单

- [ ] 继承 `BaseStrategy`,实现 `generate_signal` 与 `get_config_schema`
- [ ] 声明 `metadata`(name 唯一、config_schema 完整、dependencies 准确)
- [ ] 用基类技术指标,避免重复造轮子
- [ ] 信号 `reason` 字段人类可读(落库审计)
- [ ] 数据不足 / 异常路径返回 `hold_signal`,绝不抛异常中断决策循环
- [ ] 在 `registry.py` 注册(或 entry_points)
- [ ] 回测 + testnet 验证后再灰度实盘
