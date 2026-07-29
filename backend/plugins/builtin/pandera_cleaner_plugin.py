"""基于 ``pandera`` 的数据清洗器插件(DataCleanerPlugin 实现)。

用 ``pandera`` DataFrame schema 对 K 线 / ticker 数据做字段类型与范围校验,
剔除异常行(价格为负 / 高低倒挂 / 量为负 / 时间戳乱序),前向填充缺失值。

输入 ``df`` 支持两种形式:
1. ``pandas.DataFrame``:需含 open / high / low / close / volume 列;
2. ``list[dict]`` / ``list[Kline]``:自动转 DataFrame。

输出 ``CleanedData``:
- ``df``:清洗后的 DataFrame(列名小写,按 open_time 升序);
- ``report``:清洗统计(``total`` / ``dropped`` / ``filled`` / ``schema_errors``);
- ``dropped``:被剔除的原始行(list[dict],审计用)。

设计要点:
- ``pandera`` / ``pandas`` 缺失时 ``clean`` 返回原始数据(降级,不阻断);
- schema 校验失败行被剔除并记录到 ``dropped``;``coerce=True`` 自动类型转换;
- 不做业务级异常检测(价格突刺),那是 ``pyod`` 插件的职责。
"""

from __future__ import annotations

import logging
from typing import Any

from plugins.base import (
    CleanedData,
    DataCleanerPlugin,
    PluginMetadata,
    PluginState,
    PluginType,
)

logger = logging.getLogger(__name__)


class PanderaCleanerPlugin(DataCleanerPlugin):
    """基于 ``pandera`` 的 K 线数据清洗插件。

    依赖 ``pandera`` + ``pandas``(均在 pyproject.toml 中声明)。依赖缺失时
    ``clean`` 返回原始数据并日志告警(降级,不阻断调用方)。
    """

    metadata = PluginMetadata(
        name="pandera_cleaner",
        version="0.1.0",
        type=PluginType.data_cleaner,
        description="基于 pandera 的 K 线数据清洗器(字段校验 / 异常剔除 / 缺失填充)",
        author="cc",
        dependencies=[],
        config_schema={
            "type": "object",
            "properties": {
                "drop_invalid": {"type": "boolean", "default": True},
                "fill_method": {
                    "type": "string",
                    "enum": ["ffill", "bfill", "none"],
                    "default": "ffill",
                },
                "sort_by": {"type": "string", "default": "open_time"},
            },
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._pandera_available: bool = False

    # ---- 生命周期 ----

    async def initialize(self, config: dict[str, Any]) -> None:
        """初始化:注入配置,探测 pandera 是否可用。"""
        self._config = dict(config)
        try:
            import pandera  # noqa: F401
            import pandas  # noqa: F401

            self._pandera_available = True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "pandera / pandas 不可用,PanderaCleanerPlugin 将降级返回原数据: %s", exc
            )
            self._pandera_available = False

    async def start(self) -> None:
        self._set_state(PluginState.running)

    async def stop(self) -> None:
        self._set_state(PluginState.stopped)

    async def health_check(self) -> bool:
        return self._state == PluginState.running

    # ---- DataCleanerPlugin 接口 ----

    async def clean(self, df: Any) -> CleanedData:
        """清洗输入数据。

        Args:
            df: 输入数据(DataFrame / list[dict] / list[Kline])。

        Returns:
            ``CleanedData`` 含清洗后数据、统计报告与被剔除行。
            依赖缺失时返回原始数据(降级)。
        """
        if not self._pandera_available:
            logger.warning("pandera 不可用,PanderaCleanerPlugin.clean 降级返回原数据")
            return CleanedData(df=df, report={"degraded": True}, dropped=[])

        pandas_df = self._to_dataframe(df)
        if pandas_df is None or len(pandas_df) == 0:
            return CleanedData(df=df, report={"total": 0, "dropped": 0, "filled": 0}, dropped=[])

        total_before = len(pandas_df)
        drop_invalid = bool(self._config.get("drop_invalid", True))
        fill_method = str(self._config.get("fill_method", "ffill"))
        sort_by = str(self._config.get("sort_by", "open_time"))

        # 排序(若指定列存在)
        if sort_by in pandas_df.columns:
            pandas_df = pandas_df.sort_values(by=sort_by).reset_index(drop=True)

        # 缺失值填充
        filled = 0
        if fill_method != "none":
            filled = int(pandas_df.isna().sum().sum())
            if fill_method == "ffill":
                pandas_df = pandas_df.ffill()
            elif fill_method == "bfill":
                pandas_df = pandas_df.bfill()
            # 前向 / 后向填充后仍可能残留 NaN(首行),dropna 兜底
            before_drop = len(pandas_df)
            pandas_df = pandas_df.dropna(subset=["open", "high", "low", "close"]).reset_index(
                drop=True
            )
            filled += before_drop - len(pandas_df)

        # schema 校验 + 异常行剔除
        dropped_rows: list[Any] = []
        schema_errors = 0
        try:
            import pandera.pandas as pa  # type: ignore[import-not-found]
        except Exception:  # noqa: BLE001 - pandera 0.20+ 命名空间兼容
            try:
                import pandera as pa  # type: ignore[no-redef]
            except Exception as exc:  # noqa: BLE001
                logger.warning("pandera 导入失败,跳过 schema 校验: %s", exc)
                pa = None  # type: ignore[assignment]

        if pa is not None:
            schema = self._build_schema(pa)
            try:
                # lazy=True 收集所有错误;coerce=True 自动类型转换
                pandas_df = schema.validate(pandas_df, lazy=True)
            except Exception as exc:  # noqa: BLE001 - pandera ValidationError
                # 校验失败:提取失败行索引,剔除并记录
                failed_indices = self._extract_failure_indices(exc)
                if failed_indices:
                    dropped_rows = pandas_df.loc[failed_indices].to_dict("records")
                    pandas_df = pandas_df.drop(index=failed_indices).reset_index(drop=True)
                    schema_errors = len(failed_indices)
                logger.debug("pandera schema 校验剔除 %d 行: %s", schema_errors, exc)

        # 业务规则校验:高低倒挂 / 价格为负 / 量为负
        if drop_invalid and len(pandas_df) > 0:
            mask_invalid = (
                (pandas_df["high"] < pandas_df["low"])
                | (pandas_df["close"] < 0)
                | (pandas_df["open"] < 0)
                | (pandas_df["high"] < 0)
                | (pandas_df["low"] < 0)
                | (pandas_df["volume"] < 0)
            )
            if mask_invalid.any():
                invalid_idx = pandas_df.index[mask_invalid].tolist()
                dropped_rows.extend(pandas_df.loc[invalid_idx].to_dict("records"))
                pandas_df = pandas_df.drop(index=invalid_idx).reset_index(drop=True)

        total_after = len(pandas_df)
        report = {
            "total": total_before,
            "dropped": total_before - total_after,
            "filled": filled,
            "schema_errors": schema_errors,
            "degraded": False,
        }
        return CleanedData(df=pandas_df, report=report, dropped=dropped_rows)

    # ---- 辅助 ----

    @staticmethod
    def _to_dataframe(df: Any) -> Any:
        """将输入统一转为 pandas DataFrame(列名小写)。"""
        try:
            import pandas as pd
        except Exception as exc:  # noqa: BLE001
            logger.warning("pandas 不可用,PanderaCleanerPlugin 无法清洗: %s", exc)
            return None

        if isinstance(df, pd.DataFrame):
            return df.rename(columns={c: str(c).lower() for c in df.columns})

        if isinstance(df, list):
            if not df:
                return pd.DataFrame()
            rows: list[dict[str, Any]] = []
            for item in df:
                if isinstance(item, dict):
                    rows.append({str(k).lower(): v for k, v in item.items()})
                else:
                    rows.append({
                        "open_time": getattr(item, "open_time", None),
                        "open": getattr(item, "open", None),
                        "high": getattr(item, "high", None),
                        "low": getattr(item, "low", None),
                        "close": getattr(item, "close", None),
                        "volume": getattr(item, "volume", 0.0),
                    })
            return pd.DataFrame(rows)

        return None

    @staticmethod
    def _build_schema(pa: Any) -> Any:
        """构建 K 线 DataFrame 校验 schema。

        字段:open_time(int/object) / open / high / low / close(float,>=0)/
        volume(float,>=0)。``high >= low`` 跨字段约束由 clean() 业务规则处理
        (pandera 跨字段约束写法繁琐,留业务层处理)。
        """
        try:
            # pandera 0.20+ 推荐 DataFrameSchema
            return pa.DataFrameSchema({
                "open": pa.Column(float, checks=pa.Check.ge(0), coerce=True, nullable=True),
                "high": pa.Column(float, checks=pa.Check.ge(0), coerce=True, nullable=True),
                "low": pa.Column(float, checks=pa.Check.ge(0), coerce=True, nullable=True),
                "close": pa.Column(float, checks=pa.Check.ge(0), coerce=True, nullable=True),
                "volume": pa.Column(float, checks=pa.Check.ge(0), coerce=True, nullable=True),
            }, strict=False)
        except Exception as exc:  # noqa: BLE001 - schema 构建失败兜底
            logger.warning("pandera schema 构建失败: %s", exc)
            return None

    @staticmethod
    def _extract_failure_indices(exc: Exception) -> list[Any]:
        """从 pandera ValidationError 异常中提取失败行索引。

        pandera 的 ``SchemaErrors`` 含 ``failure_cases`` 属性,带 ``index`` 列。
        """
        failure_cases = getattr(exc, "failure_cases", None)
        if failure_cases is None:
            return []
        try:
            if hasattr(failure_cases, "index"):
                # 去重保序
                seen: set[Any] = set()
                result: list[Any] = []
                for idx in failure_cases["index"].tolist() if "index" in failure_cases else []:
                    if idx not in seen:
                        seen.add(idx)
                        result.append(idx)
                return result
        except Exception:  # noqa: BLE001
            return []
        return []


__all__ = ["PanderaCleanerPlugin"]
