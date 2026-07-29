"""多周期共振评分:趋势 / 动量 / 结构 / 波动率四维共振。

设计目标:
- 趋势共振(trend):多周期 EMA 方向一致率(EMA50 vs EMA20 斜率方向);
- 动量共振(momentum):多周期 RSI 方向一致率(RSI > 50 视为多头);
- 结构共振(structure):多周期高低点结构一致率(最新高低点是否同步抬升 / 下移);
- 波动率共振(volatility):多周期 ATR 波动率收敛度(各周期 ATR% 标准差越小越共振)。

每个维度评分 [0, 100],综合共振分按权重加权(默认 趋势 0.4 / 动量 0.25 /
结构 0.2 / 波动率 0.15)。共振评分作为决策置信度加权因子注入决策上下文。

算法非占位:均基于实际指标序列计算,无数据时返回 50(中性)。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any

from common.converters import to_float as _to_float_shared

logger = logging.getLogger(__name__)

# 默认共振权重(综合分加权)
DEFAULT_WEIGHTS: dict[str, float] = {
    "trend": 0.40,
    "momentum": 0.25,
    "structure": 0.20,
    "volatility": 0.15,
}

# 中性评分(无数据时返回,避免极端化)
NEUTRAL_SCORE: float = 50.0


@dataclass
class ResonanceScores:
    """多周期共振评分结果。

    Attributes:
        trend: 趋势共振 [0, 100];
        momentum: 动量共振 [0, 100];
        structure: 结构共振 [0, 100];
        volatility: 波动率共振 [0, 100];
        composite: 综合共振分(加权)[0, 100];
        weights: 实际使用的权重;
        per_timeframe: 各周期参与计算时的局部指标(供调试 / 审计)。
    """

    trend: float
    momentum: float
    structure: float
    volatility: float
    composite: float
    weights: dict[str, float] = field(default_factory=dict)
    per_timeframe: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """转为可序列化字典(注入决策上下文用)。"""
        return {
            "trend": round(self.trend, 2),
            "momentum": round(self.momentum, 2),
            "structure": round(self.structure, 2),
            "volatility": round(self.volatility, 2),
            "composite": round(self.composite, 2),
            "weights": self.weights,
            "per_timeframe": self.per_timeframe,
        }


# ---------------- 趋势共振 ----------------


def compute_trend_resonance(per_tf_indicators: dict[str, dict[str, Any]]) -> float:
    """趋势共振:多周期 EMA 方向一致率。

    对每个周期:用 EMA20 vs EMA50 判断方向(EMA20 > EMA50 = 多头 = +1;
    EMA20 < EMA50 = 空头 = -1;数据缺失 = 0)。一致率 = |∑方向| / 周期数,
    再映射到 [0, 100]:100% 一致 → 100;50% 一致 → 50;完全分歧 → 0。

    Args:
        per_tf_indicators: ``{timeframe: {"ema20": float, "ema50": float, ...}}``。

    Returns:
        趋势共振评分 [0, 100];无数据返回 NEUTRAL_SCORE。
    """
    if not per_tf_indicators:
        return NEUTRAL_SCORE

    directions: list[int] = []
    for tf, ind in per_tf_indicators.items():
        ema20 = _extract_value(ind, "ema20", "ema")
        ema50 = _extract_value(ind, "ema50", "ema")
        if ema20 is None or ema50 is None:
            continue
        if ema20 > ema50:
            directions.append(1)
        elif ema20 < ema50:
            directions.append(-1)
        else:
            directions.append(0)

    if not directions:
        return NEUTRAL_SCORE

    # 一致性:|∑| / N(0=完全分歧,1=完全一致)
    consistency = abs(sum(directions)) / len(directions)
    # 方向偏置:多头占比 / 空头占比,用于略加权(纯一致但中性 0 不应记满分)
    # 若所有方向都是 0(ema 相等),视为无趋势,返回 50
    if all(d == 0 for d in directions):
        return NEUTRAL_SCORE

    return consistency * 100.0


# ---------------- 动量共振 ----------------


def compute_momentum_resonance(per_tf_indicators: dict[str, dict[str, Any]]) -> float:
    """动量共振:多周期 RSI 方向一致率。

    对每个周期:RSI > 55 = 多头(+1);RSI < 45 = 空头(-1);45-55 = 中性(0)。
    一致率同趋势共振算法。

    Args:
        per_tf_indicators: ``{timeframe: {"rsi14": float, ...}}``。

    Returns:
        动量共振评分 [0, 100]。
    """
    if not per_tf_indicators:
        return NEUTRAL_SCORE

    directions: list[int] = []
    for tf, ind in per_tf_indicators.items():
        rsi = _extract_value(ind, "rsi14", "rsi")
        if rsi is None:
            continue
        if rsi > 55:
            directions.append(1)
        elif rsi < 45:
            directions.append(-1)
        else:
            directions.append(0)

    if not directions:
        return NEUTRAL_SCORE

    if all(d == 0 for d in directions):
        return NEUTRAL_SCORE

    consistency = abs(sum(directions)) / len(directions)
    return consistency * 100.0


# ---------------- 结构共振 ----------------


def compute_structure_resonance(
    per_tf_klines: dict[str, list[Any]],
    lookback: int = 20,
) -> float:
    """结构共振:多周期高低点结构一致率。

    对每个周期:取最近 ``lookback`` 根 K 线,比较前后半段的高低点:
    - 后半段 high 最高 > 前半段 high 最高 + 后半段 low 最低 > 前半段 low 最低
      → 抬升结构(+1,多头);
    - 后半段 high 最高 < 前半段 high 最高 + 后半段 low 最低 < 前半段 low 最低
      → 下移结构(-1,空头);
    - 否则 → 震荡(0)。
    一致率同上。

    Args:
        per_tf_klines: ``{timeframe: [Kline, ...]}`` 或
            ``{timeframe: [[o,h,l,c,v], ...]}``。
        lookback: 结构回看 K 线数(每个周期至少需要 2*lookback/2 根)。

    Returns:
        结构共振评分 [0, 100]。
    """
    if not per_tf_klines:
        return NEUTRAL_SCORE

    directions: list[int] = []
    for tf, klines in per_tf_klines.items():
        highs, lows = _extract_highs_lows(klines)
        if len(highs) < max(4, lookback):
            continue
        window = lookback if len(highs) >= lookback else len(highs) // 2
        if window < 2:
            continue
        recent_high = max(highs[-window:])
        prev_high = max(highs[-2 * window : -window]) if len(highs) >= 2 * window else max(highs[:-window])
        recent_low = min(lows[-window:])
        prev_low = min(lows[-2 * window : -window]) if len(lows) >= 2 * window else min(lows[:-window])

        if recent_high > prev_high and recent_low > prev_low:
            directions.append(1)
        elif recent_high < prev_high and recent_low < prev_low:
            directions.append(-1)
        else:
            directions.append(0)

    if not directions:
        return NEUTRAL_SCORE

    if all(d == 0 for d in directions):
        return NEUTRAL_SCORE

    consistency = abs(sum(directions)) / len(directions)
    return consistency * 100.0


# ---------------- 波动率共振 ----------------


def compute_volatility_resonance(
    per_tf_indicators: dict[str, dict[str, Any]],
    per_tf_klines: dict[str, list[Any]] | None = None,
) -> float:
    """波动率共振:多周期 ATR 波动率收敛度。

    对每个周期:计算 ATR%(ATR/close*100);各周期 ATR% 越接近(标准差小)
    → 波动率结构越收敛 → 共振分越高。映射:cv = std/mean(变异系数),
    评分 = max(0, 100 - cv * 200)(cv=0 → 100;cv=0.5 → 0)。

    Args:
        per_tf_indicators: ``{timeframe: {"atr14": float, ...}}``。
        per_tf_klines: 备用,当 atr14 缺失时从 K 线序列直接计算。

    Returns:
        波动率共振评分 [0, 100]。
    """
    if not per_tf_indicators and not per_tf_klines:
        return NEUTRAL_SCORE

    atr_pcts: list[float] = []
    for tf, ind in per_tf_indicators.items():
        atr = _extract_value(ind, "atr14", "atr")
        close = _extract_value(ind, "price_last", "close")
        if atr is not None and close and close > 0:
            atr_pcts.append(atr / close * 100.0)
            continue
        # 备用:从 K 线序列计算 ATR%
        if per_tf_klines and tf in per_tf_klines:
            atr_pct = _compute_atr_percent(per_tf_klines[tf])
            if atr_pct is not None:
                atr_pcts.append(atr_pct)

    if len(atr_pcts) < 2:
        return NEUTRAL_SCORE

    mean_atr = sum(atr_pcts) / len(atr_pcts)
    if mean_atr <= 0:
        return NEUTRAL_SCORE
    variance = sum((x - mean_atr) ** 2 for x in atr_pcts) / len(atr_pcts)
    std = math.sqrt(variance)
    cv = std / mean_atr  # 变异系数
    score = max(0.0, 100.0 - cv * 200.0)
    return min(100.0, score)


# ---------------- 综合共振 ----------------


def compute_composite_resonance(
    trend: float,
    momentum: float,
    structure: float,
    volatility: float,
    weights: dict[str, float] | None = None,
) -> float:
    """综合共振分:四维加权求和。

    Args:
        trend / momentum / structure / volatility: 各维度评分 [0, 100]。
        weights: 权重字典,默认 ``DEFAULT_WEIGHTS``;权重之和无需为 1(自动归一化)。

    Returns:
        综合共振分 [0, 100]。
    """
    w = weights or DEFAULT_WEIGHTS
    total_w = w.get("trend", 0) + w.get("momentum", 0) + w.get("structure", 0) + w.get("volatility", 0)
    if total_w <= 0:
        return NEUTRAL_SCORE
    composite = (
        trend * w.get("trend", 0)
        + momentum * w.get("momentum", 0)
        + structure * w.get("structure", 0)
        + volatility * w.get("volatility", 0)
    ) / total_w
    return max(0.0, min(100.0, composite))


# ---------------- 工具 ----------------


def _extract_value(ind: dict[str, Any], *keys: str) -> float | None:
    """从指标字典中按优先级 key 提取标量值。

    支持嵌套:``ind["ema"]["ema20"]`` 或 ``ind["ema20"]``;``ind["rsi14"]`` 或
    ``ind["rsi"]``。
    """
    for k in keys:
        if k in ind:
            v = ind[k]
            # 嵌套 dict(如 {"ema": {"ema20": ...}})
            if isinstance(v, dict):
                for sub_k in (f"{k}20", f"{k}14", k):
                    if sub_k in v and v[sub_k] is not None:
                        return _to_float(v[sub_k])
                continue
            if v is not None:
                return _to_float(v)
    return None


def _to_float(v: Any) -> float | None:
    """安全转 float;失败返回 None。

    2026-07-26 DRY:统一走 common.converters.to_float(语义等价:None/异常/NaN/inf → None)。
    """
    return _to_float_shared(v, default=None)


def _extract_highs_lows(klines: list[Any]) -> tuple[list[float], list[float]]:
    """从 K 线序列提取 highs / lows(兼容 dict / list / 对象)。"""
    highs: list[float] = []
    lows: list[float] = []
    for k in klines:
        if isinstance(k, dict):
            h = k.get("high")
            lo = k.get("low")
        elif isinstance(k, (list, tuple)):
            if len(k) >= 5:
                h = k[2]
                lo = k[3]
            else:
                continue
        else:
            h = getattr(k, "high", None)
            lo = getattr(k, "low", None)
        if h is None or lo is None:
            continue
        highs.append(float(h))
        lows.append(float(lo))
    return highs, lows


def _compute_atr_percent(klines: list[Any], period: int = 14) -> float | None:
    """从 K 线序列计算 ATR%(降级路径,无 atr14 指标时用)。"""
    try:
        from ai.rules.base_strategy import BaseStrategy

        _, highs, lows, closes, _ = BaseStrategy._extract_ohlcv(klines)
        atr = BaseStrategy.atr(highs, lows, closes, period)
        if atr is None or not closes or closes[-1] == 0:
            return None
        return atr / closes[-1] * 100.0
    except Exception as exc:  # noqa: BLE001
        logger.debug("[resonance] ATR% 计算失败: %s", exc)
        return None


__all__ = [
    "ResonanceScores",
    "DEFAULT_WEIGHTS",
    "NEUTRAL_SCORE",
    "compute_trend_resonance",
    "compute_momentum_resonance",
    "compute_structure_resonance",
    "compute_volatility_resonance",
    "compute_composite_resonance",
]
