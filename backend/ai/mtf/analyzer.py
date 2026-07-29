"""多周期 MTF 分析器(Multi-Timeframe Analyzer)。

设计目标:
- 接受自定义周期组合(如 ["1m","5m","15m","1h","4h","1d"]);
- 对每个周期独立计算技术指标(RSI / MACD / EMA / SMA / BOLL / ATR,通过
  ``common.indicators.calculate_indicators`` 适配层调用 ``ta`` 库);
- 跨周期共振评分(趋势 / 动量 / 结构 / 波动率,各 0-100,综合加权),由
  ``ai.mtf.resonance`` 模块实现;
- 共振评分作为决策置信度加权因子,通过 ``MTFResult`` 注入决策上下文。

使用方式::

    analyzer = MTFAnalyzer(timeframes=["1h", "4h", "1d"])
    result = analyzer.analyze({"1h": klines_1h, "4h": klines_4h, "1d": klines_1d})
    if result.composite_resonance > 70:
        # 多周期共振,提升决策置信度
        decision.confidence *= result.composite_resonance / 100.0
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from common.converters import to_float as _to_float_shared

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
from ai.mtf.presets import (
    BUILTIN_PRESETS,
    DEFAULT_PRESET_NAME,
    resolve_timeframes,
)
from common.indicators import calculate_indicators

logger = logging.getLogger(__name__)

# 默认周期组合
DEFAULT_TIMEFRAMES: list[str] = list(BUILTIN_PRESETS[DEFAULT_PRESET_NAME])

# 默认计算的指标列表(供 ``calculate_indicators`` 使用)
DEFAULT_INDICATORS: list[str] = ["rsi", "macd", "ema", "sma", "boll", "atr"]


# ---------------- 结果数据结构 ----------------


@dataclass
class MTFResult:
    """多周期分析结果。

    Attributes:
        timeframes: 实际分析的周期列表(顺序与输入一致);
        per_timeframe_indicators: 各周期的指标字典
            ``{tf: {rsi14, macd, ema, sma, boll, atr14, price_last, ...}}``;
        resonance: ``ResonanceScores`` 共振评分对象;
        composite_resonance: 综合共振分 [0, 100](便捷字段,等同
            ``resonance.composite``);
        confidence_weight: 决策置信度加权因子(综合共振分 / 100,范围 [0, 1]);
        direction_bias: 方向偏置(``bullish`` / ``bearish`` / ``neutral``),
            基于多周期 EMA 与 RSI 综合判断;
        note: 备注(数据不足等)。
    """

    timeframes: list[str]
    per_timeframe_indicators: dict[str, dict[str, Any]] = field(default_factory=dict)
    resonance: ResonanceScores = field(
        default_factory=lambda: ResonanceScores(
            trend=NEUTRAL_SCORE,
            momentum=NEUTRAL_SCORE,
            structure=NEUTRAL_SCORE,
            volatility=NEUTRAL_SCORE,
            composite=NEUTRAL_SCORE,
        )
    )
    composite_resonance: float = NEUTRAL_SCORE
    confidence_weight: float = NEUTRAL_SCORE / 100.0
    direction_bias: str = "neutral"
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        """转为可序列化字典(注入决策上下文用)。"""
        return {
            "timeframes": self.timeframes,
            "per_timeframe_indicators": self.per_timeframe_indicators,
            "resonance": self.resonance.to_dict(),
            "composite_resonance": round(self.composite_resonance, 2),
            "confidence_weight": round(self.confidence_weight, 4),
            "direction_bias": self.direction_bias,
            "note": self.note,
        }


# ---------------- MTFAnalyzer ----------------


class MTFAnalyzer:
    """多周期 MTF 分析器。

    Args:
        timeframes: 周期组合,如 ``["1m","5m","15m","1h","4h","1d"]``;
            ``None`` 或空时用 ``DEFAULT_TIMEFRAMES``;也可传内置预设名
            (``scalper`` / ``intraday`` / ``swing`` / ``position`` / ``full``)。
        indicators: 每个周期计算的指标列表,默认 ``DEFAULT_INDICATORS``;
        weights: 共振评分权重,默认 ``DEFAULT_WEIGHTS``;
        structure_lookback: 结构共振的回看 K 线数(默认 20)。
    """

    def __init__(
        self,
        timeframes: list[str] | str | None = None,
        indicators: list[str] | None = None,
        weights: dict[str, float] | None = None,
        structure_lookback: int = 20,
    ) -> None:
        self.timeframes: list[str] = resolve_timeframes(timeframes)
        self.indicators: list[str] = list(indicators or DEFAULT_INDICATORS)
        self.weights: dict[str, float] = dict(weights or DEFAULT_WEIGHTS)
        self.structure_lookback = max(4, int(structure_lookback))

    # ---------------- 主入口 ----------------

    def analyze(self, per_tf_klines: dict[str, Any]) -> MTFResult:
        """对多周期 K 线执行 MTF 分析。

        Args:
            per_tf_klines: ``{timeframe: klines}``,klines 可为 pandas DataFrame /
                list[list] / list[dict] / list[Kline]。仅 ``self.timeframes`` 中
                存在的周期会被分析;其他周期忽略。

        Returns:
            ``MTFResult``,包含各周期指标 + 共振评分 + 方向偏置 + 置信度加权因子。
        """
        if not per_tf_klines:
            return MTFResult(
                timeframes=self.timeframes,
                note="输入 K 线字典为空",
            )

        # 1) 对每个周期独立计算指标
        per_tf_indicators: dict[str, dict[str, Any]] = {}
        analyzed_klines: dict[str, Any] = {}
        for tf in self.timeframes:
            klines = per_tf_klines.get(tf)
            if klines is None or _is_empty_klines(klines):
                logger.debug("[mtf] 周期 %s 无 K 线数据,跳过", tf)
                continue
            try:
                ind = calculate_indicators(klines, self.indicators)
            except Exception as exc:  # noqa: BLE001
                logger.debug("[mtf] 周期 %s 指标计算失败: %s", tf, exc)
                continue
            # 补充最新价(供波动率共振用 ATR% 计算)
            ind["price_last"] = _last_close(klines)
            per_tf_indicators[tf] = ind
            analyzed_klines[tf] = klines

        if not per_tf_indicators:
            return MTFResult(
                timeframes=self.timeframes,
                note="无周期完成指标计算",
            )

        # 2) 计算四维共振评分
        trend = compute_trend_resonance(per_tf_indicators)
        momentum = compute_momentum_resonance(per_tf_indicators)
        structure = compute_structure_resonance(
            analyzed_klines, lookback=self.structure_lookback
        )
        volatility = compute_volatility_resonance(per_tf_indicators, analyzed_klines)
        composite = compute_composite_resonance(
            trend, momentum, structure, volatility, self.weights
        )

        resonance = ResonanceScores(
            trend=trend,
            momentum=momentum,
            structure=structure,
            volatility=volatility,
            composite=composite,
            weights=self.weights,
            per_timeframe={
                tf: {
                    "price_last": ind.get("price_last"),
                    "rsi14": ind.get("rsi14"),
                    "ema": ind.get("ema"),
                    "atr14": ind.get("atr14"),
                }
                for tf, ind in per_tf_indicators.items()
            },
        )

        # 3) 方向偏置:多周期 EMA20 vs EMA50 + RSI 多空计数
        direction_bias = _compute_direction_bias(per_tf_indicators)

        return MTFResult(
            timeframes=list(per_tf_indicators.keys()),
            per_timeframe_indicators=per_tf_indicators,
            resonance=resonance,
            composite_resonance=composite,
            confidence_weight=composite / 100.0,
            direction_bias=direction_bias,
        )

    # ---------------- 便捷方法 ----------------

    def analyze_single_timeframe(self, klines: Any, timeframe: str = "1h") -> dict[str, Any]:
        """对单周期 K 线计算指标(不做共振分析,供调试 / 单周期决策用)。"""
        ind = calculate_indicators(klines, self.indicators)
        ind["price_last"] = _last_close(klines)
        ind["timeframe"] = timeframe
        return ind


# ---------------- 工具 ----------------


def _is_empty_klines(klines: Any) -> bool:
    """判断 K 线输入是否为空。"""
    if klines is None:
        return True
    if hasattr(klines, "__len__"):
        try:
            return len(klines) == 0
        except Exception:  # noqa: BLE001
            return True
    return False


def _last_close(klines: Any) -> float | None:
    """提取 K 线序列最后一根的收盘价。"""
    try:
        if not klines:
            return None
        last = klines[-1] if hasattr(klines, "__getitem__") else None
        if last is None:
            return None
        if isinstance(last, dict):
            return _to_float(last.get("close"))
        if isinstance(last, (list, tuple)) and len(last) >= 5:
            return _to_float(last[4])
        return _to_float(getattr(last, "close", None))
    except Exception:  # noqa: BLE001
        return None


def _to_float(v: Any) -> float | None:
    """安全转 float。

    2026-07-26 DRY:统一走 common.converters.to_float(语义等价:None/异常/NaN/inf → None)。
    """
    return _to_float_shared(v, default=None)


def _compute_direction_bias(per_tf_indicators: dict[str, dict[str, Any]]) -> str:
    """基于多周期 EMA 与 RSI 综合判断方向偏置。

    - 多头得分:+1(EMA20>EMA50) + 0.5(RSI>55);
    - 空头得分:+1(EMA20<EMA50) + 0.5(RSI<45);
    - 总分差(bull - bear)> 0.5 → ``bullish``;< -0.5 → ``bearish``;否则 ``neutral``。
    """
    bull_score = 0.0
    bear_score = 0.0
    n = 0
    for tf, ind in per_tf_indicators.items():
        ema = ind.get("ema") or {}
        ema20 = _to_float(ema.get("ema20")) if isinstance(ema, dict) else None
        ema50 = _to_float(ema.get("ema50")) if isinstance(ema, dict) else None
        rsi = _to_float(ind.get("rsi14"))
        if ema20 is not None and ema50 is not None:
            if ema20 > ema50:
                bull_score += 1.0
            elif ema20 < ema50:
                bear_score += 1.0
        if rsi is not None:
            if rsi > 55:
                bull_score += 0.5
            elif rsi < 45:
                bear_score += 0.5
        n += 1

    if n == 0:
        return "neutral"
    diff = (bull_score - bear_score) / n
    if diff > 0.5:
        return "bullish"
    if diff < -0.5:
        return "bearish"
    return "neutral"


__all__ = [
    "MTFAnalyzer",
    "MTFResult",
    "DEFAULT_TIMEFRAMES",
    "DEFAULT_INDICATORS",
]
