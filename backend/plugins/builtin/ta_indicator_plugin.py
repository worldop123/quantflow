"""基于 ``ta`` 库的技术指标计算器插件(IndicatorPlugin 实现)。

包装 ``ta`` 库(纯 Python,免 C 依赖)的全部常用指标,以
``IndicatorPlugin.calculate(df, params) -> dict`` 接口对外暴露。

输入 ``df`` 支持两种形式:
1. ``pandas.DataFrame``:需含 open / high / low / close / volume 列(列名大小写不敏感);
2. ``list[dict]`` / ``list[Kline]``:每元素含上述字段(自动转 DataFrame)。

输出指标字典,键名以 ``ta_`` 前缀避免与其他指标插件冲突:
- ``ta_rsi``:RSI(默认 14 周期,可由 params["rsi_period"] 覆盖);
- ``ta_macd``:MACD(含 macd / signal / histogram 三个子序列);
- ``ta_sma`` / ``ta_ema``:移动平均(周期由 params["ma_period"] 指定,默认 20);
- ``ta_boll``:布林带(含 upper / middle / lower);
- ``ta_atr``:ATR(默认 14 周期)。

设计要点:
- 纯计算,无 I/O;``ta`` 库未安装时 ``calculate`` 返回空字典并日志告警(降级);
- 指标值为等长列表(与输入 K 线对齐,预热期为 ``None``),便于调用方按索引回填;
- ``params`` 仅覆盖默认周期,未提供的指标使用默认参数计算。
"""

from __future__ import annotations

import logging
from typing import Any

from plugins.base import IndicatorPlugin, PluginMetadata, PluginState, PluginType

logger = logging.getLogger(__name__)


class TAIndicatorPlugin(IndicatorPlugin):
    """基于 ``ta`` 库的技术指标插件。

    依赖 ``pandas`` + ``ta``(均在 pyproject.toml 中声明)。``ta`` 缺失时
    ``calculate`` 返回空字典并日志告警,不影响其他插件。
    """

    metadata = PluginMetadata(
        name="ta_indicator",
        version="0.1.0",
        type=PluginType.indicator,
        description="基于 ta 库的技术指标计算器(RSI / MACD / SMA / EMA / BOLL / ATR)",
        author="cc",
        dependencies=[],
        config_schema={
            "type": "object",
            "properties": {
                "rsi_period": {"type": "integer", "default": 14},
                "ma_period": {"type": "integer", "default": 20},
                "boll_period": {"type": "integer", "default": 20},
                "boll_std": {"type": "number", "default": 2.0},
                "atr_period": {"type": "integer", "default": 14},
            },
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._ta_available: bool = False

    # ---- 生命周期 ----

    async def initialize(self, config: dict[str, Any]) -> None:
        """初始化:注入配置,探测 ta 库是否可用。"""
        self._config = dict(config)
        try:
            import ta  # noqa: F401 - 仅探测可用性

            self._ta_available = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("ta 库不可用,TAIndicatorPlugin 将降级返回空结果: %s", exc)
            self._ta_available = False

    async def start(self) -> None:
        self._set_state(PluginState.running)

    async def stop(self) -> None:
        self._set_state(PluginState.stopped)

    async def health_check(self) -> bool:
        """健康检查:状态为 running 即可用(ta 库缺失时仍可用,仅返回空结果)。"""
        return self._state == PluginState.running

    # ---- IndicatorPlugin 接口 ----

    async def calculate(
        self, df: Any, params: dict[str, Any]
    ) -> dict[str, Any]:
        """计算技术指标。

        Args:
            df: K 线数据(DataFrame / list[dict] / list[Kline])。
            params: 指标参数(覆盖默认)。

        Returns:
            指标字典,键为 ``ta_<name>``,值为数值序列(等长,预热期为 None)。
            ``ta`` 库不可用时返回空字典。
        """
        if not self._ta_available:
            logger.warning("ta 库不可用,TAIndicatorPlugin.calculate 返回空结果")
            return {}

        pandas_df = self._to_dataframe(df)
        if pandas_df is None or len(pandas_df) == 0:
            return {}

        rsi_period = int(params.get("rsi_period", self._config.get("rsi_period", 14)))
        ma_period = int(params.get("ma_period", self._config.get("ma_period", 20)))
        boll_period = int(params.get("boll_period", self._config.get("boll_period", 20)))
        boll_std = float(params.get("boll_std", self._config.get("boll_std", 2.0)))
        atr_period = int(params.get("atr_period", self._config.get("atr_period", 14)))

        result: dict[str, Any] = {}
        try:
            import ta

            closes = pandas_df["close"]
            highs = pandas_df["high"]
            lows = pandas_df["low"]
            volumes = pandas_df.get("volume")

            # RSI
            rsi = ta.momentum.RSIIndicator(close=closes, window=rsi_period).rsi()
            result["ta_rsi"] = self._series_to_list(rsi)

            # MACD
            macd_obj = ta.trend.MACD(close=closes)
            result["ta_macd"] = {
                "macd": self._series_to_list(macd_obj.macd()),
                "signal": self._series_to_list(macd_obj.macd_signal()),
                "histogram": self._series_to_list(macd_obj.macd_diff()),
            }

            # SMA / EMA
            result["ta_sma"] = self._series_to_list(
                ta.trend.sma_indicator(close=closes, window=ma_period)
            )
            result["ta_ema"] = self._series_to_list(
                ta.trend.ema_indicator(close=closes, window=ma_period)
            )

            # 布林带
            boll = ta.volatility.BollingerBands(
                close=closes, window=boll_period, window_dev=boll_std
            )
            result["ta_boll"] = {
                "upper": self._series_to_list(boll.bollinger_hband()),
                "middle": self._series_to_list(boll.bollinger_mavg()),
                "lower": self._series_to_list(boll.bollinger_lband()),
            }

            # ATR
            atr = ta.volatility.AverageTrueRange(
                high=highs, low=lows, close=closes, window=atr_period
            ).average_true_range()
            result["ta_atr"] = self._series_to_list(atr)

            # OBV(需要成交量)
            if volumes is not None:
                obv = ta.volume.OnBalanceVolumeIndicator(
                    close=closes, volume=volumes
                ).on_balance_volume()
                result["ta_obv"] = self._series_to_list(obv)
        except Exception as exc:  # noqa: BLE001 - 单指标失败不阻断其他
            logger.warning("TAIndicatorPlugin 部分指标计算失败: %s", exc)

        return result

    # ---- 辅助 ----

    @staticmethod
    def _to_dataframe(df: Any) -> Any:
        """将输入统一转为 pandas DataFrame(列名小写)。

        - DataFrame:直接返回(列名小写化);
        - list[dict] / list[Kline]:转 DataFrame;
        - 其他:返回 None。
        """
        try:
            import pandas as pd
        except Exception as exc:  # noqa: BLE001
            logger.warning("pandas 不可用,TAIndicatorPlugin 无法计算: %s", exc)
            return None

        if isinstance(df, pd.DataFrame):
            # 列名小写化(兼容 Open/High/Low/Close/Volume)
            df = df.rename(columns={c: str(c).lower() for c in df.columns})
            # 确保必要列存在
            for col in ("open", "high", "low", "close"):
                if col not in df.columns:
                    logger.warning("DataFrame 缺少列 %s,无法计算指标", col)
                    return None
            if "volume" not in df.columns:
                df["volume"] = 0.0
            return df

        if isinstance(df, list):
            if not df:
                return pd.DataFrame()
            rows: list[dict[str, Any]] = []
            for item in df:
                if isinstance(item, dict):
                    rows.append({str(k).lower(): v for k, v in item.items()})
                else:
                    # 假定为 Kline pydantic 模型(属性访问)
                    rows.append({
                        "open": getattr(item, "open", None),
                        "high": getattr(item, "high", None),
                        "low": getattr(item, "low", None),
                        "close": getattr(item, "close", None),
                        "volume": getattr(item, "volume", 0.0),
                    })
            return pd.DataFrame(rows)

        return None

    @staticmethod
    def _series_to_list(series: Any) -> list[Any]:
        """pandas Series -> list,NaN 转 None(便于 JSON 序列化)。"""
        try:
            import pandas as pd

            return [None if pd.isna(v) else float(v) for v in series.tolist()]
        except Exception:  # noqa: BLE001 - 兜底:直接转 list
            try:
                return list(series)
            except Exception:  # noqa: BLE001
                return []


__all__ = ["TAIndicatorPlugin"]
