"""开源策略集合(社区贡献 / 经典策略移植)。

本包收录 GitHub 量化社区广泛流传的经典策略实现,统一适配到项目 ``BaseStrategy``
接口,无需任何外部依赖(全部使用基类内置技术指标 SMA/EMA/RSI/ATR/MACD/BOLL)。

设计原则:
1. **纯 Python 实现**:不引入 ta-lib / pandas-ta / finta 等第三方库,避免平台
   兼容性问题(Windows TA-Lib 编译困难是常见痛点),所有指标调用基类静态方法;
2. **零额外依赖**:仅需项目已有模块(``ai.rules.base_strategy`` / ``common.config``
   / ``plugins.base``),开箱即用;
3. **统一接口**:每个策略类继承 ``BaseStrategy``,实现 ``generate_signal``,
   通过 ``PluginMetadata`` 注册到 ``PluginManager`` + ``PluginRegistry``,
   自动出现在前端策略选择器与策略市场页;
4. **可回测**:与 ``backtest/`` 引擎兼容,所有策略可在策略回测页直接验证。

收录策略(8 个,涵盖趋势/均值回归/突破/动量四大风格):

| 文件 | 策略名 | 风格 | 经典来源 |
| --- | --- | --- | --- |
| ma_crossover.py | 双均线交叉(金叉死叉) | 趋势 | 经典技术分析 |
| macd_strategy.py | MACD 柱状图交叉 | 趋势 | Gerald Appel (1979) |
| supertrend.py | Supertrend ATR 趋势线 | 趋势 | Oliver Seban |
| bollinger_squeeze.py | 布林带挤压突破 | 突破 | John Bollinger |
| dual_thrust.py | Dual Thrust 区间突破 | 突破 | Michael Chalek |
| rsi_divergence.py | RSI 顶底背离 | 动量 | J. Welles Wilder |
| vwap_reversion.py | VWAP 均值回归 | 均值回归 | 机构日内策略 |
| chandelier_exit.py | 吊灯止损趋势跟踪 | 趋势 | Charles Le Beau |

参考文献(策略思路来源,非代码引用):
- https://github.com/freqtrade/freqtrade-strategies(社区策略集)
- https://github.com/TrendFollowing/TrendFollowing(趋势跟踪经典实现)
- https://github.com/bukosabino/ta(技术指标参考实现)
- TradingView 公开脚本社区

注:本包内策略为参考社区思路**独立实现**,代码原创,无第三方代码引用,
故无 LICENSE 冲突;策略思路本身属于公开技术分析方法。
"""

from ai.rules.opensource.bollinger_squeeze import BollingerSqueezeStrategy
from ai.rules.opensource.chandelier_exit import ChandelierExitStrategy
from ai.rules.opensource.dual_thrust import DualThrustStrategy
from ai.rules.opensource.ma_crossover import MACrossoverStrategy
from ai.rules.opensource.macd_strategy import MACDCrossoverStrategy
from ai.rules.opensource.rsi_divergence import RSIDivergenceStrategy
from ai.rules.opensource.supertrend import SupertrendStrategy
from ai.rules.opensource.vwap_reversion import VWAPReversionStrategy

__all__ = [
    "MACrossoverStrategy",
    "MACDCrossoverStrategy",
    "SupertrendStrategy",
    "BollingerSqueezeStrategy",
    "DualThrustStrategy",
    "RSIDivergenceStrategy",
    "VWAPReversionStrategy",
    "ChandelierExitStrategy",
]
