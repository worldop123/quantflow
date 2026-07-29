"""时间周期动态管理:支持列表 / 校验 / 年化系数 / 秒数转换。

设计目标(GI-1 阶段 1.2):
- **零硬编码**:原 ``backtest/routes.py`` 的 ``TIMEFRAME_PERIODS_PER_YEAR`` 字典为硬编码,
  新增周期需改多处;本模块通过**解析 timeframe 字符串**动态推导年化系数与秒数,
  新增周期只需在 ``config.supported_timeframes`` 登记,无需改代码。
- **单一数据源**:支持列表来自 ``config.supported_timeframes``,校验/枚举/前端对齐全部读它。
- **稳定降级**:无法识别的周期字符串走保守默认(按日线年化),不抛错。

年化系数推导依据:加密货币 7×24 全年交易,一年 = 365 天 = 31_536_000 秒。
``periods_per_year = 31_536_000 / timeframe_seconds``。
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache

from common.config import settings

logger = logging.getLogger(__name__)

# 加密货币全年秒数(365 天 × 24 小时 × 60 分 × 60 秒,7×24 不停盘)
_SECS_PER_YEAR: int = 365 * 24 * 60 * 60

# 时间周期正则:数字 + 单位(m 分钟 / h 小时 / d 天 / w 周)
_TIMEFRAME_RE = re.compile(r"^(\d+)([mhdw])$", re.IGNORECASE)

# 单位 -> 秒数(基础时间换算,非业务常量)
_UNIT_SECONDS: dict[str, int] = {
    "m": 60,
    "h": 60 * 60,
    "d": 24 * 60 * 60,
    "w": 7 * 24 * 60 * 60,
}


def get_supported_timeframes() -> list[str]:
    """返回支持的时间周期列表(来自 config,动态可配)。"""
    return list(settings.supported_timeframes)


def is_supported_timeframe(timeframe: str) -> bool:
    """校验时间周期是否在支持列表内。

    空值或非字符串返回 False;大小写不敏感比对。
    """
    if not isinstance(timeframe, str) or not timeframe:
        return False
    return timeframe.lower() in {tf.lower() for tf in settings.supported_timeframes}


@lru_cache(maxsize=128)
def timeframe_to_seconds(timeframe: str) -> int:
    """将时间周期字符串解析为秒数。

    支持格式:``1m`` / ``5m`` / ``1h`` / ``4h`` / ``1d`` / ``1w`` 等(数字 + m/h/d/w)。
    无法解析时返回 0(调用方应做防御处理)。

    Examples:
        >>> timeframe_to_seconds("1m")
        60
        >>> timeframe_to_seconds("1h")
        3600
        >>> timeframe_to_seconds("1d")
        86400
    """
    if not isinstance(timeframe, str) or not timeframe:
        return 0
    match = _TIMEFRAME_RE.match(timeframe.strip())
    if not match:
        logger.warning("[timeframes] 无法解析的时间周期: %s", timeframe)
        return 0
    value = int(match.group(1))
    unit = match.group(2).lower()
    return value * _UNIT_SECONDS[unit]


@lru_cache(maxsize=128)
def periods_per_year(timeframe: str) -> int:
    """计算时间周期每年的周期数(用于年化收益率)。

    推导公式:``31_536_000 / timeframe_seconds``。
    无法识别的周期走保守默认 365(按日线年化),避免除零。

    Examples:
        >>> periods_per_year("1m")
        525600
        >>> periods_per_year("1h")
        8760
        >>> periods_per_year("1d")
        365
    """
    secs = timeframe_to_seconds(timeframe)
    if secs <= 0:
        logger.warning("[timeframes] 周期 %s 解析失败,年化按 365(日线)降级", timeframe)
        return 365
    return _SECS_PER_YEAR // secs


def validate_timeframe(timeframe: str) -> str:
    """校验并归一化时间周期,返回小写形式。

    不在支持列表内时抛 ValueError(供 API 层转 400)。
    """
    if not is_supported_timeframe(timeframe):
        supported = ", ".join(settings.supported_timeframes)
        raise ValueError(
            f"不支持的时间周期: {timeframe!r}(支持: {supported})"
        )
    return timeframe.lower()


def normalize_timeframe(timeframe: str) -> str:
    """归一化时间周期为小写(不校验是否支持,仅格式化)。"""
    if not isinstance(timeframe, str):
        return ""
    return timeframe.strip().lower()


__all__ = [
    "get_supported_timeframes",
    "is_supported_timeframe",
    "timeframe_to_seconds",
    "periods_per_year",
    "validate_timeframe",
    "normalize_timeframe",
]
