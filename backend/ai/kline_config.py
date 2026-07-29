"""K 线时间段配置(2026-07-27 用户需求)。

用户在创建 AI 交易员时可配置 K 线时间段与投喂根数,支持三种模式:
- **手动指定**:``["1m", "1h", "4h"]`` —— 原样返回(去重保序)。
- **AI 全自动决策**:``["auto"]`` —— 由 ``AUTO_TIMEFRAMES`` 展开为短/中/长周期组合,
  兼顾响应速度与趋势判断(过多周期会拖慢决策)。
- **全部标准时间段**:``["all"]`` —— 由 ``ALL_STANDARD_TIMEFRAMES`` 展开为 15 个周期,
  数据量最大、清洗最全,适合深度分析。

本模块为 ``trader_engine`` / ``orchestrator`` 等多个组件提供**统一**的展开逻辑,
避免各处重复实现导致行为不一致(此前 orchestrator 直接调用 ``resolve_timeframes``
不会展开 auto/all,导致 ``["auto"]`` 被当作普通周期去拉 K 线 → MTF 分析失败)。
"""

from __future__ import annotations

# 交易所支持的全部标准周期(ccxt 通用)。
# 与 trader_engine.ALL_STANDARD_TIMEFRAMES 历史定义保持一致,供 "all" 模式展开。
# 注意:12h 是小时(非 12m 分钟),与交易所 ccxt 标准对齐。
ALL_STANDARD_TIMEFRAMES: list[str] = [
    "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h",
    "6h", "8h", "12h", "1d", "3d", "1w", "1M",
]

# "auto" 模式下 AI 全自动决策的默认周期组合
# (覆盖短/中/长周期,兼顾响应速度与趋势判断;过多周期会拖慢决策)。
AUTO_TIMEFRAMES: list[str] = ["5m", "15m", "1h", "4h", "1d"]

# 默认周期组合(配置为空时的回退值,与历史行为保持一致)
DEFAULT_TIMEFRAMES: list[str] = ["1m", "1h"]

# kline_limit 默认值 / 上下限(与 saas/trader_routes.py 的 Field 约束一致)
DEFAULT_KLINE_LIMIT: int = 300
MIN_KLINE_LIMIT: int = 50
MAX_KLINE_LIMIT: int = 2000


def resolve_kline_timeframes(raw: list[str] | None) -> list[str]:
    """将用户配置的 ``kline_timeframes`` 展开为实际周期列表。

    支持三种模式(2026-07-27 用户需求):
    - ``None`` / ``[]``: 回退 ``DEFAULT_TIMEFRAMES``(通常 ``["1m", "1h"]``)。
    - ``["auto"]``: AI 全自动决策,使用 ``AUTO_TIMEFRAMES``(短/中/长覆盖)。
    - ``["all"]``: 全部标准时间段(15 个周期,数据量最大,清洗最全)。
    - ``["1m", "1h", ...]``: 手动指定,原样返回(去重保序)。

    大小写不敏感;``auto`` / ``all`` 与具体周期可混用,但一旦出现 ``all``
    则直接返回全量(``all`` 优先级最高),其次 ``auto``。
    """
    if not raw:
        return list(DEFAULT_TIMEFRAMES)
    # 展开特殊模式(大小写不敏感)
    lowered = [str(t).lower() for t in raw]
    if "all" in lowered:
        return list(ALL_STANDARD_TIMEFRAMES)
    if "auto" in lowered:
        return list(AUTO_TIMEFRAMES)
    # 手动指定:去重保序
    seen: set[str] = set()
    result: list[str] = []
    for tf in lowered:
        if tf not in seen:
            seen.add(tf)
            result.append(tf)
    return result or list(DEFAULT_TIMEFRAMES)


def resolve_kline_limit(raw: int | None) -> int:
    """归一化 ``kline_limit``:None → 默认值;越界则夹到 [MIN, MAX]。"""
    if raw is None:
        return DEFAULT_KLINE_LIMIT
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_KLINE_LIMIT
    if val < MIN_KLINE_LIMIT:
        return MIN_KLINE_LIMIT
    if val > MAX_KLINE_LIMIT:
        return MAX_KLINE_LIMIT
    return val


__all__ = [
    "ALL_STANDARD_TIMEFRAMES",
    "AUTO_TIMEFRAMES",
    "DEFAULT_TIMEFRAMES",
    "DEFAULT_KLINE_LIMIT",
    "MIN_KLINE_LIMIT",
    "MAX_KLINE_LIMIT",
    "resolve_kline_timeframes",
    "resolve_kline_limit",
]
