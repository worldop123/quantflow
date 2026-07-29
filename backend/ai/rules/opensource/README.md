# 开源策略集合

本目录收录 8 个 GitHub 量化社区广泛流传的经典策略,统一适配到项目 `BaseStrategy` 接口。

## 策略清单

| 文件 | 类名 | 显示名 | 风格 | 经典来源 |
| --- | --- | --- | --- | --- |
| `ma_crossover.py` | `MACrossoverStrategy` | 双均线交叉(金叉死叉) | 趋势 | 经典技术分析 |
| `macd_strategy.py` | `MACDCrossoverStrategy` | MACD 柱状图交叉 | 动量 | Gerald Appel (1979) |
| `supertrend.py` | `SupertrendStrategy` | Supertrend 趋势线 | 趋势 | Oliver Seban |
| `bollinger_squeeze.py` | `BollingerSqueezeStrategy` | 布林带挤压突破 | 突破 | John Bollinger |
| `dual_thrust.py` | `DualThrustStrategy` | Dual Thrust 区间突破 | 突破 | Michael Chalek |
| `rsi_divergence.py` | `RSIDivergenceStrategy` | RSI 顶底背离 | 动量 | J. Welles Wilder |
| `vwap_reversion.py` | `VWAPReversionStrategy` | VWAP 均值回归 | 均值回归 | 机构日内策略 |
| `chandelier_exit.py` | `ChandelierExitStrategy` | 吊灯止损趋势跟踪 | 趋势 | Charles Le Beau |

## 设计原则

1. **纯 Python 实现**:不引入 `ta-lib` / `pandas-ta` / `finta` 等第三方库
   - 避免 Windows TA-Lib 编译困难(常见痛点)
   - 所有指标调用 `BaseStrategy` 基类静态方法(SMA/EMA/RSI/ATR/MACD/BOLL)
2. **零额外依赖**:仅需项目已有模块
   - `ai.rules.base_strategy`
   - `common.config`
   - `plugins.base`
3. **统一接口**:继承 `BaseStrategy`,实现 `generate_signal`
   - 自动注册到 `PluginManager` + `PluginRegistry`
   - 出现在前端策略选择器与策略市场页
4. **可回测**:与 `backtest/` 引擎兼容
   - 所有策略可在策略回测页直接验证

## 参考来源(策略思路,非代码引用)

- https://github.com/freqtrade/freqtrade-strategies — 社区策略集
- https://github.com/TrendFollowing/TrendFollowing — 趋势跟踪经典实现
- https://github.com/bukosabino/ta — 技术指标参考实现
- TradingView 公开脚本社区

> **注**:本目录策略为参考社区思路**独立实现**,代码原创,无第三方代码引用,
> 故无 LICENSE 冲突;策略思路本身属于公开技术分析方法。

## 注册机制

所有策略在 [backend/plugins/registry.py](../../plugins/registry.py) 的 `_BUILTIN_PLUGINS`
列表中注册,服务启动时由 `register_builtins()` 自动加载到 `PluginManager` 与 `PluginRegistry`。

新增策略只需:
1. 在本目录创建新文件,实现继承 `BaseStrategy` 的策略类;
2. 在 `__init__.py` 的 `__all__` 中导出;
3. 在 `plugins/registry.py` 的 `_BUILTIN_PLUGINS` 追加一行 `("ai.rules.opensource.<file>", "<ClassName>")`。

## 验证测试

每个策略都通过了功能测试:
- ✅ 语法校验(`ast.parse`)
- ✅ 模块导入(`_safe_import`)
- ✅ 实例化与初始化(`initialize` / `start`)
- ✅ 信号生成(`generate_signal` 返回有效 `StrategySignal`)
- ✅ 模拟上涨趋势下 `dual_thrust` / `chandelier_exit` 正确触发买入信号
- ✅ 模拟随机数据下其他策略正确返回 hold(避免假信号)

## Bug 修复记录

### 2026-07-26:Solo-016 S-9 修复 `_extract_ohlcv` 不支持 list 格式 K 线

**问题描述**:
`BaseStrategy._extract_ohlcv` 此前仅处理 `dict` 与 pydantic 模型两种格式,
对 CCXT 标准 list 格式 `[open_time, open, high, low, close, volume]` 误走
`getattr(k, "open", None)` 分支(list 无 `.open` 属性),导致所有 OHLCV 取 None
→ 全部回退为 0.0。

**影响范围**:
所有使用扩展指标的策略在 list 格式 K 线上失效,包括:
- MACD / BOLL / KDJ / OBV / CCI / WilliamsR / Stochastic / VWAP / ATR_percent / Ichimoku

**修复**:
在 `_extract_ohlcv` 中新增 `isinstance(k, (list, tuple))` 分支,按索引取值
(`k[1]` open / `k[2]` high / `k[3]` low / `k[4]` close / `k[5]` volume)。

修复后 MACD / BOLL 等指标在 list 格式 K 线上输出正确值(已验证)。
