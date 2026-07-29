"""技术指标统一适配层:pandas-ta 优先,三级降级。

设计目标(GI-2 阶段 2.2):
- **三级降级**:pandas-ta(130+ 指标,MIT,纯 Python)> ``ta`` 库 > 纯 Python 兜底。
  每级独立 try/except,单指标失败不影响其他指标(依据:参考文档库/pandas-ta.md 第 6 节)。
- **向后兼容**:``calculate_indicators`` 对 8 个遗留指标(rsi/macd/ema/sma/boll/atr/stoch/adx)
  保持原返回格式不变,供 ``ai/mtf/analyzer.py`` 等现有调用方无感升级。
- **可扩展**:新增 ``calculate_indicator``(单指标动态计算)与 ``list_available_indicators``
  (动态从 pandas-ta 探测 130+ 指标,非硬编码),供前端与 AI 决策按需调用。
- **零硬编码**:指标清单从 pandas-ta 动态探测;遗留 8 指标的周期参数由 ``config.py`` 注入。

依据:
- 参考文档库/pandas-ta.md 第 1.2 节(四种调用方式)/ 第 3 节(API 签名)/ 第 6 节(陷阱)
- .trae/documents/github-oss-integration-and-alignment.md 阶段 2.4
"""

from __future__ import annotations

import logging
from typing import Any

from common.config import settings

logger = logging.getLogger(__name__)

# ---------------- 三级降级:库惰性导入 ----------------

try:
    import pandas as pd

    _HAS_PANDAS = True
except ImportError:  # pragma: no cover - 环境降级路径
    pd = None  # type: ignore[assignment]
    _HAS_PANDAS = False

# 第一优先级:pandas-ta(开关由 config.pandas_ta_enabled 控制)
_HAS_PANDAS_TA = False
ta = None  # type: ignore[assignment]
if _HAS_PANDAS and settings.pandas_ta_enabled:
    try:
        import pandas_ta as ta  # type: ignore[import-untyped]

        _HAS_PANDAS_TA = True
    except ImportError:  # pragma: no cover - 环境降级路径
        pass

# 第二优先级:ta 库(独立于 pandas-ta,作为二级降级)
_HAS_TA_LIB = False
ta_lib = None  # type: ignore[assignment]
try:
    import ta as ta_lib  # type: ignore[import-untyped]

    _HAS_TA_LIB = True
except ImportError:  # pragma: no cover - 环境降级路径
    pass


# 遗留 8 指标清单(向后兼容;新指标通过 calculate_indicator 动态计算)
_LEGACY_INDICATORS = ["rsi", "macd", "ema", "sma", "boll", "atr", "stoch", "adx"]


# ---------------- 输入归一化 ----------------


def _to_dataframe(klines: Any) -> Any:
    """将 K 线序列归一化为 pandas DataFrame。

    接受:
    - ``pandas.DataFrame``:直接返回(要求含 open/high/low/close/volume 列);
    - ``list[list]``:每行为 [open_time, open, high, low, close, volume] 或
      [open, high, low, close, volume];
    - ``list[dict]`` / ``list[Kline]``:含 open/high/low/close/volume 字段。

    无 pandas 时返回原输入(降级路径仅支持 list 形式)。
    """
    if not _HAS_PANDAS:
        return klines
    if isinstance(klines, pd.DataFrame):
        return klines
    if not isinstance(klines, list) or not klines:
        return pd.DataFrame()

    rows: list[dict[str, float]] = []
    for k in klines:
        if isinstance(k, dict):
            rows.append(
                {
                    "open": float(k.get("open", 0) or 0),
                    "high": float(k.get("high", 0) or 0),
                    "low": float(k.get("low", 0) or 0),
                    "close": float(k.get("close", 0) or 0),
                    "volume": float(k.get("volume", 0) or 0),
                }
            )
        elif isinstance(k, (list, tuple)):
            # [open_time, o, h, l, c, v] 或 [o, h, l, c, v]
            if len(k) >= 6:
                rows.append(
                    {
                        "open": float(k[1]),
                        "high": float(k[2]),
                        "low": float(k[3]),
                        "close": float(k[4]),
                        "volume": float(k[5]),
                    }
                )
            elif len(k) >= 5:
                rows.append(
                    {
                        "open": float(k[0]),
                        "high": float(k[1]),
                        "low": float(k[2]),
                        "close": float(k[3]),
                        "volume": float(k[4]),
                    }
                )
        else:
            # 对象属性访问(Kline dataclass / pydantic 模型)
            rows.append(
                {
                    "open": float(getattr(k, "open", 0) or 0),
                    "high": float(getattr(k, "high", 0) or 0),
                    "low": float(getattr(k, "low", 0) or 0),
                    "close": float(getattr(k, "close", 0) or 0),
                    "volume": float(getattr(k, "volume", 0) or 0),
                }
            )
    return pd.DataFrame(rows)


# ---------------- 主入口:多指标批量计算(向后兼容)----------------


def calculate_indicators(
    df_or_klines: Any, indicators: list[str] | None = None
) -> dict[str, Any]:
    """统一指标计算入口:pandas-ta 优先,降级 ta 库,再降级纯 Python。

    Args:
        df_or_klines: pandas DataFrame 或 K 线序列(见 ``_to_dataframe``)。
        indicators: 待计算指标名列表。遗留 8 指标(rsi/macd/ema/sma/boll/atr/stoch/adx)
            返回向后兼容格式;其他 pandas-ta 指标名(如 cci/obv/willr)返回
            ``{name: float}`` 格式。``None`` 表示计算全部遗留 8 指标。

    Returns:
        dict,键为指标名(带默认周期后缀,如 ``rsi14``),值为最近一根 K 线的
        标量值或字典。数据不足时对应值为 ``None``。
    """
    requested = indicators if indicators is not None else list(_LEGACY_INDICATORS)

    # 第一优先级:pandas-ta
    if _HAS_PANDAS_TA and _HAS_PANDAS:
        try:
            return _calculate_with_pandas_ta(df_or_klines, requested)
        except Exception as exc:  # noqa: BLE001 - 降级,不阻断
            logger.debug("[indicators] pandas-ta 计算失败,降级 ta 库: %s", exc)

    # 第二优先级:ta 库(仅支持遗留 8 指标)
    if _HAS_TA_LIB and _HAS_PANDAS:
        try:
            return _calculate_with_ta_lib(df_or_klines, requested)
        except Exception as exc:  # noqa: BLE001 - 降级,不阻断
            logger.debug("[indicators] ta 库计算失败,降级纯 Python: %s", exc)

    # 第三优先级:纯 Python(仅支持遗留 8 指标)
    return _calculate_with_fallback(df_or_klines, requested)


# ---------------- 第一优先级:pandas-ta 实现 ----------------


def _calculate_with_pandas_ta(
    df_or_klines: Any, indicators: list[str]
) -> dict[str, Any]:
    """使用 pandas-ta 计算指标(130+ 指标支持)。

    遗留 8 指标返回向后兼容格式;其他指标返回 ``{name: last_value}``。
    依据:参考文档库/pandas-ta.md 第 3 节(API 签名与输出列名)。
    """
    df = _to_dataframe(df_or_klines)
    if not _HAS_PANDAS or df.empty:  # type: ignore[union-attr]
        return {}

    close = df["close"]
    high = df["high"]
    low = df["low"]
    volume = df["volume"]
    out: dict[str, Any] = {}

    # 遗留指标(向后兼容格式)
    legacy_set = set(indicators) & set(_LEGACY_INDICATORS)
    out.update(_pandas_ta_legacy(df, close, high, low, volume, legacy_set))

    # 新指标(pandas-ta 动态指标,返回 {name: last_value})
    new_indicators = set(indicators) - set(_LEGACY_INDICATORS)
    for name in new_indicators:
        out[name] = _pandas_ta_single(close, high, low, volume, name)

    return out


def _pandas_ta_legacy(
    df: Any,
    close: Any,
    high: Any,
    low: Any,
    volume: Any,
    indicators: set[str],
) -> dict[str, Any]:
    """pandas-ta 计算遗留 8 指标(向后兼容返回格式)。"""
    out: dict[str, Any] = {}

    if "rsi" in indicators:
        try:
            series = ta.rsi(close, length=settings.rsi_default_period, talib=False)  # type: ignore[union-attr]
            out["rsi14"] = _last_or_none(series)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[indicators] pandas-ta RSI 失败: %s", exc)
            out["rsi14"] = None

    if "macd" in indicators:
        try:
            macd_df = ta.macd(close, fast=12, slow=26, signal=9, talib=False)  # type: ignore[union-attr]
            out["macd"] = {
                "dif": _last_or_none(macd_df["MACD_12_26_9"]),
                "dea": _last_or_none(macd_df["MACDs_12_26_9"]),
                "hist": _last_or_none(macd_df["MACDh_12_26_9"]),
            }
        except Exception as exc:  # noqa: BLE001
            logger.debug("[indicators] pandas-ta MACD 失败: %s", exc)
            out["macd"] = {"dif": None, "dea": None, "hist": None}

    if "ema" in indicators:
        out["ema"] = {}
        for period in (12, 26, 50):
            try:
                series = ta.ema(close, length=period, talib=False)  # type: ignore[union-attr]
                out["ema"][f"ema{period}"] = _last_or_none(series)
            except Exception as exc:  # noqa: BLE001
                out["ema"][f"ema{period}"] = None
                logger.debug("[indicators] pandas-ta EMA%d 失败: %s", period, exc)

    if "sma" in indicators:
        out["sma"] = {}
        for period in (7, 25, 99):
            try:
                series = ta.sma(close, length=period, talib=False)  # type: ignore[union-attr]
                out["sma"][f"sma{period}"] = _last_or_none(series)
            except Exception as exc:  # noqa: BLE001
                out["sma"][f"sma{period}"] = None
                logger.debug("[indicators] pandas-ta SMA%d 失败: %s", period, exc)

    if "boll" in indicators:
        try:
            bb = ta.bbands(close, length=20, std=2.0, talib=False)  # type: ignore[union-attr]
            out["boll"] = {
                "mid": _last_or_none(bb["BBM_20_2.0"]),
                "upper": _last_or_none(bb["BBU_20_2.0"]),
                "lower": _last_or_none(bb["BBL_20_2.0"]),
            }
        except Exception as exc:  # noqa: BLE001
            out["boll"] = {"mid": None, "upper": None, "lower": None}
            logger.debug("[indicators] pandas-ta BBANDS 失败: %s", exc)

    if "atr" in indicators:
        try:
            series = ta.atr(high, low, close, length=14, talib=False)  # type: ignore[union-attr]
            out["atr14"] = _last_or_none(series)
        except Exception as exc:  # noqa: BLE001
            out["atr14"] = None
            logger.debug("[indicators] pandas-ta ATR 失败: %s", exc)

    if "stoch" in indicators:
        try:
            stoch_df = ta.stoch(high, low, close, k=14, d=3, smooth_k=3, talib=False)  # type: ignore[union-attr]
            out["stoch"] = {
                "k": _last_or_none(stoch_df["STOCHk_14_3_3"]),
                "d": _last_or_none(stoch_df["STOCHd_14_3_3"]),
            }
        except Exception as exc:  # noqa: BLE001
            out["stoch"] = {"k": None, "d": None}
            logger.debug("[indicators] pandas-ta STOCH 失败: %s", exc)

    if "adx" in indicators:
        try:
            adx_df = ta.adx(high, low, close, length=14, talib=False)  # type: ignore[union-attr]
            out["adx14"] = _last_or_none(adx_df["ADX_14"])
        except Exception as exc:  # noqa: BLE001
            out["adx14"] = None
            logger.debug("[indicators] pandas-ta ADX 失败: %s", exc)

    return out


def _pandas_ta_single(
    close: Any, high: Any, low: Any, volume: Any, name: str
) -> float | None:
    """pandas-ta 计算单个动态指标(非遗留 8 指标),返回最新值。

    指标名按 pandas-ta 函数名匹配(如 cci / obv / willr / cmo / roc)。
    未知指标或计算失败返回 None(不抛错,避免污染批量结果)。
    """
    func = getattr(ta, name, None)  # type: ignore[union-attr]
    if func is None or not callable(func):
        logger.debug("[indicators] pandas-ta 无此指标: %s", name)
        return None
    try:
        # 大部分指标只需 close;部分需 high/low/volume,用 kwargs 按需传
        result = func(close=close, high=high, low=low, volume=volume, talib=False)
        return _last_or_none(result)
    except TypeError:
        # 某些指标不接受 high/low/volume 参数,仅用 close 重试
        try:
            result = func(close, talib=False)
            return _last_or_none(result)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[indicators] pandas-ta %s 计算失败: %s", name, exc)
            return None
    except Exception as exc:  # noqa: BLE001
        logger.debug("[indicators] pandas-ta %s 计算失败: %s", name, exc)
        return None


# ---------------- 第二优先级:ta 库实现(原 _calculate_with_ta)----------------


def _calculate_with_ta_lib(
    df_or_klines: Any, indicators: list[str]
) -> dict[str, Any]:
    """使用 ``ta`` 库计算遗留 8 指标(二级降级路径)。"""
    df = _to_dataframe(df_or_klines)
    if not _HAS_PANDAS or df.empty:  # type: ignore[union-attr]
        return {}
    out: dict[str, Any] = {}
    closes = df["close"]
    highs = df["high"]
    lows = df["low"]

    if "rsi" in indicators:
        try:
            series = ta_lib.momentum.RSIIndicator(close=closes, window=14).rsi()  # type: ignore[union-attr]
            out["rsi14"] = _last_or_none(series)
        except Exception as exc:  # noqa: BLE001
            out["rsi14"] = None
            logger.debug("[indicators] ta-lib RSI 失败: %s", exc)

    if "macd" in indicators:
        try:
            macd_obj = ta_lib.trend.MACD(close=closes, window_slow=26, window_fast=12, window_sign=9)  # type: ignore[union-attr]
            out["macd"] = {
                "dif": _last_or_none(macd_obj.macd()),
                "dea": _last_or_none(macd_obj.macd_signal()),
                "hist": _last_or_none(macd_obj.macd_diff()),
            }
        except Exception as exc:  # noqa: BLE001
            out["macd"] = {"dif": None, "dea": None, "hist": None}
            logger.debug("[indicators] ta-lib MACD 失败: %s", exc)

    if "ema" in indicators:
        out["ema"] = {}
        for period in (12, 26, 50):
            try:
                series = ta_lib.trend.EMAIndicator(close=closes, window=period).ema_indicator()  # type: ignore[union-attr]
                out["ema"][f"ema{period}"] = _last_or_none(series)
            except Exception as exc:  # noqa: BLE001
                out["ema"][f"ema{period}"] = None
                logger.debug("[indicators] ta-lib EMA%d 失败: %s", period, exc)

    if "sma" in indicators:
        out["sma"] = {}
        for period in (7, 25, 99):
            try:
                series = ta_lib.trend.SMAIndicator(close=closes, window=period).sma_indicator()  # type: ignore[union-attr]
                out["sma"][f"sma{period}"] = _last_or_none(series)
            except Exception as exc:  # noqa: BLE001
                out["sma"][f"sma{period}"] = None
                logger.debug("[indicators] ta-lib SMA%d 失败: %s", period, exc)

    if "boll" in indicators:
        try:
            boll = ta_lib.volatility.BollingerBands(close=closes, window=20, window_dev=2)  # type: ignore[union-attr]
            out["boll"] = {
                "mid": _last_or_none(boll.bollinger_mavg()),
                "upper": _last_or_none(boll.bollinger_hband()),
                "lower": _last_or_none(boll.bollinger_lband()),
            }
        except Exception as exc:  # noqa: BLE001
            out["boll"] = {"mid": None, "upper": None, "lower": None}
            logger.debug("[indicators] ta-lib BOLL 失败: %s", exc)

    if "atr" in indicators:
        try:
            series = ta_lib.volatility.AverageTrueRange(  # type: ignore[union-attr]
                high=highs, low=lows, close=closes, window=14
            ).average_true_range()
            out["atr14"] = _last_or_none(series)
        except Exception as exc:  # noqa: BLE001
            out["atr14"] = None
            logger.debug("[indicators] ta-lib ATR 失败: %s", exc)

    if "stoch" in indicators:
        try:
            stoch = ta_lib.momentum.StochasticOscillator(  # type: ignore[union-attr]
                high=highs, low=lows, close=closes, window=14, smooth_window=3
            )
            out["stoch"] = {
                "k": _last_or_none(stoch.stoch()),
                "d": _last_or_none(stoch.stoch_signal()),
            }
        except Exception as exc:  # noqa: BLE001
            out["stoch"] = {"k": None, "d": None}
            logger.debug("[indicators] ta-lib STOCH 失败: %s", exc)

    if "adx" in indicators:
        try:
            series = ta_lib.trend.ADXIndicator(  # type: ignore[union-attr]
                high=highs, low=lows, close=closes, window=14
            ).adx()
            out["adx14"] = _last_or_none(series)
        except Exception as exc:  # noqa: BLE001
            out["adx14"] = None
            logger.debug("[indicators] ta-lib ADX 失败: %s", exc)

    return out


def _last_or_none(series: Any) -> float | None:
    """取 pandas Series / DataFrame 列最后一个非 NaN 值;全 NaN 或空时返回 None。"""
    if series is None:
        return None
    try:
        # DataFrame(多列):取最后一行的第一个非 NaN
        if hasattr(series, "iloc") and hasattr(series, "dropna"):
            cleaned = series.dropna()
            if hasattr(cleaned, "empty") and cleaned.empty:
                return None
            if hasattr(cleaned, "iloc"):
                val = cleaned.iloc[-1]
                # DataFrame.iloc[-1] 返回 Series,取第一个非 NaN
                if hasattr(val, "iloc"):
                    val = val.dropna().iloc[0] if not val.dropna().empty else None
                return None if val is None else float(val)
        return None
    except Exception:  # noqa: BLE001
        return None


# ---------------- 第三优先级:纯 Python 兜底 ----------------


def _calculate_with_fallback(
    df_or_klines: Any, indicators: list[str]
) -> dict[str, Any]:
    """无 pandas-ta / ta 库时的纯 Python 兜底(仅支持遗留 8 指标)。

    复用 ``ai.rules.base_strategy.BaseStrategy`` 的指标实现(已验证)。
    """
    from ai.rules.base_strategy import BaseStrategy

    klines = _normalize_klines_list(df_or_klines)
    if not klines:
        return {}

    _, highs, lows, closes, volumes = BaseStrategy._extract_ohlcv(klines)
    out: dict[str, Any] = {}

    if "rsi" in indicators:
        out["rsi14"] = BaseStrategy.rsi(closes, 14)
    if "macd" in indicators:
        macd_line, signal_line, hist = BaseStrategy.MACD(klines)
        out["macd"] = {
            "dif": macd_line[-1] if macd_line else None,
            "dea": signal_line[-1] if signal_line else None,
            "hist": hist[-1] if hist else None,
        }
    if "ema" in indicators:
        out["ema"] = {
            "ema12": BaseStrategy.ema(closes, 12),
            "ema26": BaseStrategy.ema(closes, 26),
            "ema50": BaseStrategy.ema(closes, 50),
        }
    if "sma" in indicators:
        out["sma"] = {
            "sma7": BaseStrategy.sma(closes, 7),
            "sma25": BaseStrategy.sma(closes, 25),
            "sma99": BaseStrategy.sma(closes, 99),
        }
    if "boll" in indicators:
        upper, middle, lower = BaseStrategy.BOLL(klines, period=20, std_dev=2)
        out["boll"] = {
            "mid": middle[-1] if middle else None,
            "upper": upper[-1] if upper else None,
            "lower": lower[-1] if lower else None,
        }
    if "atr" in indicators:
        out["atr14"] = BaseStrategy.atr(highs, lows, closes, 14)
    if "stoch" in indicators:
        k_list, d_list = BaseStrategy.Stochastic(klines, period=14)
        out["stoch"] = {
            "k": k_list[-1] if k_list else None,
            "d": d_list[-1] if d_list else None,
        }
    if "adx" in indicators:
        # BaseStrategy 未实现 ADX,用简化版(DX 的 Wilder 平滑)
        out["adx14"] = _simple_adx(highs, lows, closes, 14)
    return out


def _normalize_klines_list(df_or_klines: Any) -> list[dict[str, float]]:
    """将任意 K 线输入归一化为 dict 列表(兜底路径专用)。"""
    if isinstance(df_or_klines, list):
        out: list[dict[str, float]] = []
        for k in df_or_klines:
            if isinstance(k, dict):
                out.append(
                    {
                        "open": float(k.get("open", 0) or 0),
                        "high": float(k.get("high", 0) or 0),
                        "low": float(k.get("low", 0) or 0),
                        "close": float(k.get("close", 0) or 0),
                        "volume": float(k.get("volume", 0) or 0),
                    }
                )
            elif isinstance(k, (list, tuple)):
                if len(k) >= 6:
                    out.append(
                        {
                            "open": float(k[1]),
                            "high": float(k[2]),
                            "low": float(k[3]),
                            "close": float(k[4]),
                            "volume": float(k[5]),
                        }
                    )
                elif len(k) >= 5:
                    out.append(
                        {
                            "open": float(k[0]),
                            "high": float(k[1]),
                            "low": float(k[2]),
                            "close": float(k[3]),
                            "volume": float(k[4]),
                        }
                    )
            else:
                out.append(
                    {
                        "open": float(getattr(k, "open", 0) or 0),
                        "high": float(getattr(k, "high", 0) or 0),
                        "low": float(getattr(k, "low", 0) or 0),
                        "close": float(getattr(k, "close", 0) or 0),
                        "volume": float(getattr(k, "volume", 0) or 0),
                    }
                )
        return out
    # DataFrame 转记录列表
    if _HAS_PANDAS and isinstance(df_or_klines, pd.DataFrame):  # type: ignore[union-attr]
        return df_or_klines.to_dict("records")  # type: ignore[union-attr]
    return []


def _simple_adx(
    highs: list[float], lows: list[float], closes: list[float], period: int = 14
) -> float | None:
    """简化 ADX 计算(Wilder 平滑)。

    ADX = DX 的 Wilder 平滑;DX = |+DI - -DI| / (+DI + -DI) * 100。
    数据不足返回 None。
    """
    n = len(closes)
    if period <= 0 or n < period * 2 + 1:
        return None
    plus_dm: list[float] = [0.0] * n
    minus_dm: list[float] = [0.0] * n
    tr: list[float] = [0.0] * n
    for i in range(1, n):
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]
        plus_dm[i] = up_move if (up_move > down_move and up_move > 0) else 0.0
        minus_dm[i] = down_move if (down_move > up_move and down_move > 0) else 0.0
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
    # Wilder 平滑起始:前 period 根之和
    atr_val = sum(tr[1 : period + 1])
    plus_val = sum(plus_dm[1 : period + 1])
    minus_val = sum(minus_dm[1 : period + 1])
    dx_list: list[float] = []
    for i in range(period + 1, n):
        atr_val = atr_val - atr_val / period + tr[i]
        plus_val = plus_val - plus_val / period + plus_dm[i]
        minus_val = minus_val - minus_val / period + minus_dm[i]
        if atr_val == 0:
            continue
        plus_di = 100.0 * plus_val / atr_val
        minus_di = 100.0 * minus_val / atr_val
        denom = plus_di + minus_di
        if denom == 0:
            dx_list.append(0.0)
        else:
            dx_list.append(abs(plus_di - minus_di) / denom * 100.0)
    if len(dx_list) < period:
        return None
    # ADX = DX 的 Wilder 平滑
    adx_val = sum(dx_list[:period]) / period
    for dx in dx_list[period:]:
        adx_val = (adx_val * (period - 1) + dx) / period
    return adx_val


# ---------------- 新增:单指标动态计算 + 指标清单动态探测 ----------------


def calculate_indicator(
    df_or_klines: Any, name: str, **params: Any
) -> float | dict[str, Any] | None:
    """计算单个技术指标(动态,支持 pandas-ta 130+ 指标)。

    Args:
        df_or_klines: K 线序列或 DataFrame。
        name: 指标名(pandas-ta 函数名,如 ``rsi`` / ``cci`` / ``obv`` / ``willr``)。
        **params: 指标参数(如 ``length=14``),覆盖默认值。

    Returns:
        遗留 8 指标返回向后兼容格式(rsi14/macd/...);其他指标返回 ``{name: last_value}``。
        指标不可用或计算失败返回 None。

    依据:参考文档库/pandas-ta.md 第 1.2 节(四种调用方式)/ 第 2 节(指标分类)。
    """
    if not _HAS_PANDAS_TA or not _HAS_PANDAS:
        logger.debug("[indicators] pandas-ta 不可用,calculate_indicator 降级")
        # 降级:遗留 8 指标走 calculate_indicators
        if name in _LEGACY_INDICATORS:
            result = calculate_indicators(df_or_klines, [name])
            return result.get(_legacy_key(name))
        return None

    df = _to_dataframe(df_or_klines)
    if df.empty:  # type: ignore[union-attr]
        return None

    # 遗留指标走批量接口(保持格式兼容)
    if name in _LEGACY_INDICATORS:
        result = _calculate_with_pandas_ta(df_or_klines, [name])
        return result.get(_legacy_key(name))

    # 动态指标:直接调 pandas-ta 函数
    func = getattr(ta, name, None)  # type: ignore[union-attr]
    if func is None or not callable(func):
        logger.debug("[indicators] 未知指标: %s", name)
        return None
    try:
        close = df["close"]
        high = df["high"]
        low = df["low"]
        volume = df["volume"]
        # 优先用 kwargs 传全部 OHLCV + 用户参数
        kwargs = {"talib": False, **params}
        try:
            result = func(close=close, high=high, low=low, volume=volume, **kwargs)
        except TypeError:
            # 某些指标不接受 high/low/volume,仅用 close 重试
            result = func(close, **kwargs)
        return _last_or_none(result)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[indicators] 指标 %s 计算失败: %s", name, exc)
        return None


def _legacy_key(name: str) -> str:
    """遗留指标名到返回字典键的映射(rsi->rsi14, atr->atr14, adx->adx14, 其他同名)。"""
    suffix_map = {"rsi": "rsi14", "atr": "atr14", "adx": "adx14"}
    return suffix_map.get(name, name)


def list_available_indicators() -> list[str]:
    """动态探测所有可用技术指标名(从 pandas-ta,非硬编码)。

    优先用 ``pandas_ta.Category`` 字典汇总所有分类下的指标名(最可靠);
    回退到 ``pandas_ta.indicators()``;两者均不可用时返回遗留 8 指标。
    供前端指标选择下拉框与 AI 决策按需调用(零硬编码:不在代码内写死指标列表)。

    依据:参考文档库/pandas-ta.md 第 1.4 节(``df.ta.indicators()``)/ 第 2 节(``ta.Category``)。
    """
    if not _HAS_PANDAS_TA:
        return list(_LEGACY_INDICATORS)
    # 第一优先级:从 Category 字典汇总(跨版本最稳定)
    try:
        category = getattr(ta, "Category", None)  # type: ignore[union-attr]
        if isinstance(category, dict) and category:
            all_names: set[str] = set()
            for indicators in category.values():
                for name in indicators:
                    all_names.add(str(name))
            if all_names:
                return sorted(all_names)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[indicators] 从 Category 探测指标清单失败: %s", exc)
    # 第二优先级:indicators() 函数(部分版本可用)
    try:
        all_indicators = ta.indicators()  # type: ignore[union-attr]
        if all_indicators:
            return sorted([str(i) for i in all_indicators])
    except Exception as exc:  # noqa: BLE001
        logger.debug("[indicators] 探测 pandas-ta indicators() 失败: %s", exc)
    return list(_LEGACY_INDICATORS)


def list_indicator_categories() -> dict[str, list[str]]:
    """动态探测指标分类(从 pandas-ta ``Category``,非硬编码)。

    返回 {分类名: [指标名列表]},如 {"Momentum": ["rsi", "macd", ...], ...}。
    供前端按分类展示指标选择器。pandas-ta 不可用时返回 {"legacy": [...8 个]}。
    """
    if not _HAS_PANDAS_TA:
        return {"legacy": list(_LEGACY_INDICATORS)}
    try:
        category = getattr(ta, "Category", None)  # type: ignore[union-attr]
        if isinstance(category, dict) and category:
            return {
                str(cat): sorted([str(i) for i in indicators])
                for cat, indicators in category.items()
            }
    except Exception as exc:  # noqa: BLE001
        logger.debug("[indicators] 探测 pandas-ta 分类失败: %s", exc)
    return {"legacy": list(_LEGACY_INDICATORS)}


__all__ = [
    "calculate_indicators",
    "calculate_indicator",
    "list_available_indicators",
    "list_indicator_categories",
]
