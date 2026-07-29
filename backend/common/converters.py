"""通用类型转换工具(Shared Type Converters)。

本模块提供跨模块复用的安全转换函数,消除分散在 positions / balance / mtf /
options / risk / market_data 等 8+ 模块中的重复 ``_to_float`` 实现(DRY)。

统一语义:
- ``to_float(v, default=None)``:None / 转换失败 / NaN / inf → ``default``;否则 → ``float(v)``。
- ``default=None``(默认):失败返回 ``None``(用于"可能缺失"的字段,如指标值)。
- ``default=0.0``:失败返回 ``0.0``(用于"必有值"的累计字段,如余额/持仓量)。
- ``default=任意值``:失败返回该值(兼容旧 ``_to_float(v, default)`` 模式)。

设计原则:
- 绝不静默吞掉致命错误:仅捕获 ``TypeError`` / ``ValueError``(类型/值错误),
  其他异常(如 ``KeyboardInterrupt``)向上传播。
- NaN / inf 视为无效:会污染下游 PnL / 指标计算,统一返回 ``default``。
- 不做范围校验:``to_float`` 是纯类型转换,业务校验(如 price > 0)由调用方负责;
  需要"正数或 None"语义请用 ``to_positive_float_or_none``。
"""

from __future__ import annotations

import math
from typing import Any


def to_float(v: Any, default: float | None = None) -> float | None:
    """安全转换为 ``float``。

    Args:
        v: 输入值,可为 ``None`` / ``int`` / ``float`` / ``str`` / ``Decimal`` 等。
        default: 转换失败时返回的值,默认 ``None``。

    Returns:
        转换后的 ``float``;或 ``default``(当 ``v`` 为 None / 转换失败 / NaN / inf)。

    Examples:
        >>> to_float("3.14")
        3.14
        >>> to_float(None) is None
        True
        >>> to_float(None, default=0.0)
        0.0
        >>> to_float("abc", default=0.0)
        0.0
        >>> to_float(float("nan")) is None
        True
        >>> to_float(float("inf")) is None
        True
    """
    if v is None:
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    # NaN / inf 会污染下游 PnL / 指标计算,统一视为无效
    if math.isnan(f) or math.isinf(f):
        return default
    return f


def to_positive_float_or_none(v: Any) -> float | None:
    """转换为正有限 ``float``;非正 / NaN / inf / 转换失败 → ``None``。

    适用于"金额 / 数量 / 价格"等业务上必须为正的字段:0 / 负数 / NaN 视为缺失。

    Examples:
        >>> to_positive_float_or_none(3.14)
        3.14
        >>> to_positive_float_or_none(0) is None
        True
        >>> to_positive_float_or_none(-1) is None
        True
        >>> to_positive_float_or_none(None) is None
        True
    """
    f = to_float(v)
    if f is None or f <= 0:
        return None
    return f


__all__ = ["to_float", "to_positive_float_or_none"]
