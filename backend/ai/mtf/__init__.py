"""多周期 MTF(Multi-Timeframe)分析子模块。

导出:
- ``MTFAnalyzer``:多周期分析器(指标 + 共振评分 + 方向偏置);
- ``MTFResult``:分析结果 dataclass;
- ``ResonanceScores``:共振评分 dataclass;
- 共振评分函数:``compute_trend_resonance`` / ``compute_momentum_resonance`` /
  ``compute_structure_resonance`` / ``compute_volatility_resonance`` /
  ``compute_composite_resonance``;
- 预设管理:``BUILTIN_PRESETS`` / ``save_preset`` / ``load_preset`` /
  ``resolve_timeframes`` 等(见 ``presets`` 模块)。

设计要点:
- 各周期指标计算通过 ``common.indicators.calculate_indicators`` 适配层(优先 ``ta``
  库,降级到 ``BaseStrategy`` 纯 Python);
- 共振评分算法为实际可用实现,基于 EMA 方向 / RSI 方向 / 高低点结构 / ATR 波动率;
- 共振评分作为决策置信度加权因子注入决策上下文。
"""

from __future__ import annotations

from ai.mtf.analyzer import (
    DEFAULT_INDICATORS,
    DEFAULT_TIMEFRAMES,
    MTFAnalyzer,
    MTFResult,
)
from ai.mtf.presets import (
    BUILTIN_PRESETS,
    DEFAULT_PRESET_NAME,
    delete_preset,
    get_builtin_preset,
    list_builtin_presets,
    list_tenant_presets,
    load_preset,
    resolve_timeframes,
    resolve_timeframes_async,
    save_preset,
)
from ai.mtf.resonance import (
    DEFAULT_WEIGHTS,
    NEUTRAL_SCORE,
    ResonanceScores,
    compute_composite_resonance,
    compute_momentum_resonance,
    compute_structure_resonance,
    compute_trend_resonance,
    compute_volatility_resonance,
)

__all__ = [
    # 分析器
    "MTFAnalyzer",
    "MTFResult",
    "DEFAULT_TIMEFRAMES",
    "DEFAULT_INDICATORS",
    # 共振评分
    "ResonanceScores",
    "DEFAULT_WEIGHTS",
    "NEUTRAL_SCORE",
    "compute_trend_resonance",
    "compute_momentum_resonance",
    "compute_structure_resonance",
    "compute_volatility_resonance",
    "compute_composite_resonance",
    # 预设
    "BUILTIN_PRESETS",
    "DEFAULT_PRESET_NAME",
    "list_builtin_presets",
    "get_builtin_preset",
    "save_preset",
    "load_preset",
    "delete_preset",
    "list_tenant_presets",
    "resolve_timeframes",
    "resolve_timeframes_async",
]
