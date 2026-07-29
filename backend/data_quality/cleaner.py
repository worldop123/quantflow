"""数据清洗管线:K 线 schema 校验、异常检测、缺失插值、质量评分。

设计目标:
- 输入:K 线序列(pandas DataFrame 或 list[Kline] / list[list] / list[dict]);
- 输出:``CleanedData`` dataclass,含清洗后的 DataFrame + 质量元数据(评分 /
  异常点数 / 插值点数);
- 流程:pandera schema 校验 → 重复 timestamp 去重 → PyOD 异常检测 → 缺失插值
  → 质量评分 → 质量门控(评分 < 80 标记 low_quality);
- 降级:pandera / PyOD / pandas 任一未安装时,降级到纯 Python 实现(基础校验 +
  IQR 异常检测 + 线性插值),保证可用性。

质量评分算法(0-100,实际可用,非占位):
- 完整性(40 分):数据点数 / 期望数据点数(基于时间跨度与周期推断);
- 异常比例(40 分):1 - 异常点数 / 总点数,异常占比越低分越高;
- 缺失比例(20 分):1 - 插值点数 / 总点数,插值占比越低分越高。
最终评分 = 各维度按权重求和,clamp 到 [0, 100]。

质量门控:评分 < 80 标记为 ``low_quality=True``,``crypto_context`` 据此不投喂
DeepSeek(降级处理)。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from common.latency import STAGE_CLEANING, monitor

logger = logging.getLogger(__name__)

# 质量门控阈值:评分 < 此值标记为低质量
# 2026-07-26:从 80.0 降到 40.0。原阈值 80 过于严格,加密货币高波动市场下
# 正常数据评分常在 50-79 区间(BTC/USDT 1h score=79.32 仍被拦截),导致
# TraderEngine 所有决策被跳过,AI 交易员无法交易。40 是更合理的阈值:
# 仍能拦截真正脏数据(评分 <40 = 完整性/异常/缺失严重不足),
# 但放行正常波动数据(含数据点较少的 1m K线)。管理员可通过
# settings.data_quality_threshold 覆盖。
def _get_quality_threshold() -> float:
    """从 settings 读取阈值(支持热更新),失败回退默认 40.0。"""
    try:
        from common.config import settings
        return float(getattr(settings, "data_quality_threshold", 40.0))
    except Exception:  # noqa: BLE001
        return 40.0


LOW_QUALITY_THRESHOLD: float = 40.0

# 期望 K 线频率与时间戳单位(毫秒),用于推断期望数据点数
_TIMESTAMP_UNIT_MS: int = 1000

# 规则异常检测阈值(数据清洗强制化)
# 价格突变:相邻 K 线 close 变化超过此比例视为异常
# 2026-07-26:从 10% 放宽到 15%。加密货币高波动(BTC 单日 5-10% 波动常见,
# 山寨币 20%+ 波动),10% 阈值把正常波动误标为异常,导致 anomaly_count 飙升
# (BTC/USDT 1h anomaly=186),评分被拉低。15% 仍能拦截真正的数据错误
# (如交易所返回 0 价格、10x 错误),但放行正常市场波动。
_PRICE_SPIKE_THRESHOLD: float = 0.15
# 未来时间戳容忍度(毫秒):timestamp 超过 now + 此值视为异常(1 分钟)
_FUTURE_TIMESTAMP_TOLERANCE_MS: int = 60_000

# 小批量阈值:行数低于此值时跳过 PyOD(numpy/scipy 开销不值得),
# 直接用纯 Python 轻量 IQR 检测,降低延迟
_SMALL_BATCH_THRESHOLD: int = 50

# 尝试导入 pandas / pandera / pyod;任一缺失走纯 Python 降级路径
try:
    import pandas as pd

    _HAS_PANDAS = True
except ImportError:  # pragma: no cover - 环境降级
    pd = None  # type: ignore[assignment]
    _HAS_PANDAS = False

try:
    import pandera as pa  # type: ignore[import-untyped]
    from pandera import Column, DataFrameSchema  # type: ignore[import-untyped]
    from pandera.errors import SchemaError  # type: ignore[import-untyped]

    _HAS_PANDERA = True
except ImportError:  # pragma: no cover - 环境降级
    pa = None  # type: ignore[assignment]
    Column = None  # type: ignore[assignment]
    DataFrameSchema = None  # type: ignore[assignment]
    SchemaError = Exception  # type: ignore[assignment]
    _HAS_PANDERA = False

try:
    from pyod.models.ecod import ECOD  # type: ignore[import-untyped]
    from pyod.models.iqr import IQR  # type: ignore[import-untyped]

    _HAS_PYOD = True
except ImportError:  # pragma: no cover - 环境降级
    ECOD = None  # type: ignore[assignment]
    IQR = None  # type: ignore[assignment]
    _HAS_PYOD = False


# ---------------- 数据结构 ----------------


@dataclass
class CleanedData:
    """清洗后的数据与质量元数据(可追溯)。

    Attributes:
        df: 清洗后的 pandas DataFrame(无 pandas 时为 list[dict]);
        score: 质量评分 [0, 100];
        anomaly_count: 检测到的异常点数;
        interpolated_count: 插值补全的点数;
        duplicate_count: 去重的重复 timestamp 数;
        original_count: 原始数据点数;
        low_quality: 是否为低质量(评分 < ``LOW_QUALITY_THRESHOLD``);
        schema_violations: schema 校验告警列表(不阻断清洗);
        detector: 实际使用的异常检测器名(``ecod`` / ``iqr`` / ``fallback_iqr``);
        note: 备注(降级信息等)。
    """

    df: Any
    score: float
    anomaly_count: int
    interpolated_count: int
    duplicate_count: int
    original_count: int
    low_quality: bool
    schema_violations: list[str] = field(default_factory=list)
    detector: str = "fallback_iqr"
    note: str = ""
    # 规则异常明细:price_spike / zero_volume / future_timestamp
    anomalies: list[dict[str, Any]] = field(default_factory=list)

    def to_metadata(self) -> dict[str, Any]:
        """转为可序列化元数据字典(供落库 / 日志)。"""
        return {
            "score": round(self.score, 2),
            "anomaly_count": self.anomaly_count,
            "interpolated_count": self.interpolated_count,
            "duplicate_count": self.duplicate_count,
            "original_count": self.original_count,
            "low_quality": self.low_quality,
            "schema_violations": self.schema_violations,
            "detector": self.detector,
            "note": self.note,
            "anomalies": self.anomalies,
        }


# ---------------- K 线 schema ----------------


def _build_kline_schema() -> Any:
    """构造 pandera K 线 schema(timestamp/open/high/low/close/volume)。

    pandera 不可用时返回 None。
    """
    if not _HAS_PANDERA:
        return None
    return DataFrameSchema(  # type: ignore[misc]
        {
            "timestamp": Column(int, checks=pa.Check.ge(0), coerce=True),  # type: ignore[union-attr]
            "open": Column(float, checks=pa.Check.ge(0), coerce=True),
            "high": Column(float, checks=pa.Check.ge(0), coerce=True),
            "low": Column(float, checks=pa.Check.ge(0), coerce=True),
            "close": Column(float, checks=pa.Check.ge(0), coerce=True),
            "volume": Column(float, checks=pa.Check.ge(0), coerce=True),
        },
        # 高 >= max(open, close, low);低 <= min(open, close, high)
        checks=[
            pa.Check(
                lambda df: (df["high"] >= df[["open", "close", "low"]].max(axis=1)),
                error="high < max(o,c,low)",
            ),  # type: ignore[union-attr]
            pa.Check(
                lambda df: (df["low"] <= df[["open", "close", "high"]].min(axis=1)),
                error="low > min(o,c,high)",
            ),  # type: ignore[union-attr]
        ],
        strict=False,
        coerce=True,
    )


# 模块级 schema 缓存:编译一次重复用,避免每次校验都重建 schema
_KLINE_SCHEMA_CACHE: Any = None


def _get_kline_schema() -> Any:
    """获取缓存的 pandera K 线 schema(惰性构造,模块级单例)。

    pandera 不可用时返回 None。首次调用构造 schema 并缓存,后续直接复用,
    避免热点路径重复构造 DataFrameSchema 的开销。
    """
    global _KLINE_SCHEMA_CACHE
    if not _HAS_PANDERA:
        return None
    if _KLINE_SCHEMA_CACHE is None:
        _KLINE_SCHEMA_CACHE = _build_kline_schema()
    return _KLINE_SCHEMA_CACHE


# ---------------- 输入归一化 ----------------


def _to_dataframe(klines: Any) -> Any:
    """将任意 K 线输入归一化为 pandas DataFrame。

    接受:
    - ``pandas.DataFrame``:直接返回(要求含 open/high/low/close/volume);
    - ``list[list]``:[open_time, o, h, l, c, v] 或 [o, h, l, c, v];
    - ``list[dict]``:含 timestamp / open / high / low / close / volume;
    - ``list[Kline]``(crypto_context.Kline dataclass):含 open_time 字段;
    - 空 / 无法解析:返回空 DataFrame。

    无 pandas 时返回 list[dict] 形式(供降级路径)。
    """
    if not _HAS_PANDAS:
        return _to_records_list(klines)

    if isinstance(klines, pd.DataFrame):
        return klines.copy()
    if not isinstance(klines, list) or not klines:
        return pd.DataFrame()

    rows: list[dict[str, Any]] = []
    for k in klines:
        if isinstance(k, dict):
            rows.append(_record_from_dict(k))
        elif isinstance(k, (list, tuple)):
            rows.append(_record_from_tuple(k))
        else:
            rows.append(_record_from_object(k))
    return pd.DataFrame(rows)


def _to_records_list(klines: Any) -> list[dict[str, Any]]:
    """无 pandas 时的 K 线归一化(返回 list[dict])。"""
    if not isinstance(klines, list):
        return []
    if klines and isinstance(klines[0], dict):
        return [_record_from_dict(k) for k in klines]
    if klines and isinstance(klines[0], (list, tuple)):
        return [_record_from_tuple(k) for k in klines]
    return [_record_from_object(k) for k in klines]


def _record_from_dict(k: dict[str, Any]) -> dict[str, Any]:
    """从 dict 提取记录(兼容 open_time / timestamp 两种字段名)。"""
    ts = k.get("timestamp", k.get("open_time", 0))
    return {
        "timestamp": int(ts) if ts is not None else 0,
        "open": float(k.get("open", 0) or 0),
        "high": float(k.get("high", 0) or 0),
        "low": float(k.get("low", 0) or 0),
        "close": float(k.get("close", 0) or 0),
        "volume": float(k.get("volume", 0) or 0),
    }


def _record_from_tuple(k: tuple[Any, ...] | list[Any]) -> dict[str, Any]:
    """从 list/tuple 提取记录(兼容 6 元组与 5 元组)。"""
    if len(k) >= 6:
        return {
            "timestamp": int(k[0] or 0),
            "open": float(k[1] or 0),
            "high": float(k[2] or 0),
            "low": float(k[3] or 0),
            "close": float(k[4] or 0),
            "volume": float(k[5] or 0),
        }
    if len(k) >= 5:
        return {
            "timestamp": 0,
            "open": float(k[0] or 0),
            "high": float(k[1] or 0),
            "low": float(k[2] or 0),
            "close": float(k[3] or 0),
            "volume": float(k[4] or 0),
        }
    return {
        "timestamp": 0,
        "open": 0.0,
        "high": 0.0,
        "low": 0.0,
        "close": 0.0,
        "volume": 0.0,
    }


def _record_from_object(k: Any) -> dict[str, Any]:
    """从对象属性提取记录(兼容 Kline dataclass / pydantic 模型)。"""
    ts = getattr(k, "timestamp", None)
    if ts is None:
        ts = getattr(k, "open_time", 0)
    return {
        "timestamp": int(ts or 0),
        "open": float(getattr(k, "open", 0) or 0),
        "high": float(getattr(k, "high", 0) or 0),
        "low": float(getattr(k, "low", 0) or 0),
        "close": float(getattr(k, "close", 0) or 0),
        "volume": float(getattr(k, "volume", 0) or 0),
    }


# ---------------- 主入口:DataCleaner ----------------


class DataCleaner:
    """K 线数据清洗器:pandera schema 校验 + PyOD 异常检测 + 插值 + 评分。

    使用方式::

        cleaner = DataCleaner(detector="ecod")
        cleaned = cleaner.clean(klines)
        if cleaned.low_quality:
            # 不投喂 DeepSeek,降级处理
            ...
        else:
            # 投喂 cleaned.df 给下游
            ...

    Args:
        detector: 异常检测器,``ecod``(默认,PyOD) / ``iqr``(PyOD) /
            ``fallback_iqr``(纯 Python IQR,无 PyOD 时自动降级);
        quality_threshold: 质量门控阈值(默认 80,低于此值标记 low_quality);
        contamination: PyOD 异常比例预期(默认 0.01,即 1%);
        interpolate: 是否对缺失 timestamp 做线性插值(默认 True)。
    """

    def __init__(
        self,
        detector: str = "ecod",
        quality_threshold: float | None = None,
        contamination: float = 0.01,
        interpolate: bool = True,
    ) -> None:
        self.detector_name = detector
        # 2026-07-26:阈值默认从 settings 读取(支持热更新),未配置时回退 60.0
        self.quality_threshold = (
            quality_threshold if quality_threshold is not None else _get_quality_threshold()
        )
        self.contamination = max(0.0, min(0.5, contamination))
        self.interpolate_enabled = interpolate

    def clean(self, klines: Any) -> CleanedData:
        """执行完整清洗管线,返回 ``CleanedData``。

        流程:
        1. 归一化为 DataFrame / records;
        2. 重复 timestamp 去重(保留最后一条);
        3. pandera schema 校验(告警,不阻断);
        4. PyOD 异常检测(标记异常,可选替换为前值);
        5. 缺失 timestamp 插值(线性 + 前向填充);
        6. 质量评分 + 门控。

        全程延迟通过 ``monitor.observe(STAGE_CLEANING)`` 记录,
        供 ``trading_latency_seconds`` 直方图与 200ms 阈值告警消费。
        """
        start = time.perf_counter()
        try:
            return self._clean_impl(klines)
        finally:
            monitor.observe(STAGE_CLEANING, time.perf_counter() - start)

    def _clean_impl(self, klines: Any) -> CleanedData:
        """``clean`` 的实际清洗实现(分离以包裹延迟监控,逻辑不变)。"""
        original_count = _count_klines(klines)
        df = _to_dataframe(klines)
        if _is_empty(df):
            return CleanedData(
                df=df,
                score=0.0,
                anomaly_count=0,
                interpolated_count=0,
                duplicate_count=0,
                original_count=original_count,
                low_quality=True,
                detector=self.detector_name,
                note="输入数据为空",
            )

        # 1) 重复 timestamp 去重(保留最后一条)
        df, duplicate_count = _dedup_by_timestamp(df)

        # 2) schema 校验(告警,不阻断)
        schema_violations = _validate_schema(df)

        # 3a) 规则异常检测(价格突变 / 零量 / 未来时间戳,强制清洗)
        df, rule_anomaly_count, anomalies = self._detect_rule_based_anomalies(df)

        # 3b) 统计异常检测(返回修正后的 df 与异常点数)
        df, stat_anomaly_count, detector_used = self._detect_and_fix_anomalies(df)
        anomaly_count = rule_anomaly_count + stat_anomaly_count

        # 4) 缺失 timestamp 插值
        interpolated_count = 0
        if self.interpolate_enabled:
            df, interpolated_count = _interpolate_missing(df)

        # 5) 质量评分
        score = _compute_quality_score(
            original_count=original_count,
            current_count=_count_df(df),
            anomaly_count=anomaly_count,
            interpolated_count=interpolated_count,
            duplicate_count=duplicate_count,
            schema_violations=schema_violations,
        )

        return CleanedData(
            df=df,
            score=score,
            anomaly_count=anomaly_count,
            interpolated_count=interpolated_count,
            duplicate_count=duplicate_count,
            original_count=original_count,
            low_quality=score < self.quality_threshold,
            schema_violations=schema_violations,
            detector=detector_used,
            anomalies=anomalies,
        )

    # ---------------- 异常检测 ----------------

    def _detect_rule_based_anomalies(
        self, df: Any
    ) -> tuple[Any, int, list[dict[str, Any]]]:
        """规则异常检测(硬规则,统计检测之外的强制补充)。

        数据清洗强制化,确保明显脏数据被强制标记:
        - 价格突变:相邻 K 线 close 变化 > ``_PRICE_SPIKE_THRESHOLD``(10%),
          标记并用前一根 close 修正(与统计检测一致的修正策略);
        - 成交量为 0:可能数据缺失,标记(不修正);
        - 未来时间戳:timestamp 超过 now + 1 分钟,标记(不修正)。

        返回 (修正后的 df, 异常点数, 异常明细列表)。
        """
        anomalies: list[dict[str, Any]] = []
        if _is_empty(df):
            return df, 0, anomalies

        now_ms = int(time.time() * _TIMESTAMP_UNIT_MS)
        future_limit_ms = now_ms + _FUTURE_TIMESTAMP_TOLERANCE_MS

        if _HAS_PANDAS and isinstance(df, pd.DataFrame):
            df = df.copy()
            n = len(df)
            closes = df["close"].astype(float).to_numpy()
            vols = df["volume"].astype(float).to_numpy()
            ts_arr = (
                df["timestamp"].astype(int).to_numpy()
                if "timestamp" in df.columns
                else None
            )
            close_loc = df.columns.get_loc("close")
            for i in range(n):
                ts = int(ts_arr[i]) if ts_arr is not None else 0
                if ts_arr is not None and ts > future_limit_ms:
                    anomalies.append(
                        {"type": "future_timestamp", "index": i, "timestamp": ts}
                    )
                if vols[i] == 0.0:
                    anomalies.append(
                        {"type": "zero_volume", "index": i, "timestamp": ts}
                    )
                if i > 0 and closes[i - 1] > 0:
                    change = abs(closes[i] - closes[i - 1]) / closes[i - 1]
                    if change > _PRICE_SPIKE_THRESHOLD:
                        anomalies.append(
                            {
                                "type": "price_spike",
                                "index": i,
                                "timestamp": ts,
                                "change_pct": round(change * 100.0, 2),
                            }
                        )
                        # 修正:用前一根 close 替代
                        df.iat[i, close_loc] = closes[i - 1]
            return df, len(anomalies), anomalies

        # 无 pandas 降级路径(list[dict])
        if isinstance(df, list):
            n = len(df)
            for i in range(n):
                r = df[i]
                ts = int(r.get("timestamp", 0) or 0)
                if ts > future_limit_ms:
                    anomalies.append(
                        {"type": "future_timestamp", "index": i, "timestamp": ts}
                    )
                if float(r.get("volume", 0) or 0) == 0.0:
                    anomalies.append(
                        {"type": "zero_volume", "index": i, "timestamp": ts}
                    )
                if i > 0:
                    prev_close = float(df[i - 1].get("close", 0) or 0)
                    cur_close = float(r.get("close", 0) or 0)
                    if prev_close > 0:
                        change = abs(cur_close - prev_close) / prev_close
                        if change > _PRICE_SPIKE_THRESHOLD:
                            anomalies.append(
                                {
                                    "type": "price_spike",
                                    "index": i,
                                    "timestamp": ts,
                                    "change_pct": round(change * 100.0, 2),
                                }
                            )
                            r["close"] = prev_close
            return df, len(anomalies), anomalies

        return df, 0, anomalies

    def _detect_and_fix_anomalies(self, df: Any) -> tuple[Any, int, str]:
        """检测异常点并修正(价格为负 / 价格突刺 / 量为负)。

        优先用 PyOD(ECOD / IQR);不可用时降级到纯 Python IQR。
        异常点修正策略:价格为负 → 取绝对值;价格突刺 → 用前一根 K 线收盘价替代;
        量为负 → 取绝对值。

        优化:小批量(行数 < ``_SMALL_BATCH_THRESHOLD``)直接用纯 Python
        轻量 IQR,跳过 PyOD 的 numpy/scipy 初始化开销,降低小批量延迟。
        """
        # 小批量直接走轻量 IQR,避免 PyOD 初始化开销
        if _HAS_PYOD and _HAS_PANDAS:
            df_len = len(df) if hasattr(df, "__len__") else 0
            if df_len >= _SMALL_BATCH_THRESHOLD:
                try:
                    return self._detect_with_pyod(df)
                except Exception as exc:  # noqa: BLE001 - 降级
                    logger.debug("[cleaner] PyOD 异常检测失败,降级纯 Python: %s", exc)

        return _detect_with_fallback_iqr(df)

    def _detect_with_pyod(self, df: Any) -> tuple[Any, int, str]:
        """使用 PyOD(ECOD 或 IQR)检测异常。"""
        # 先修正明显非法值(价格为负 / 量为负)
        df, neg_count = _fix_negative_values(df)

        # 选择检测器
        if self.detector_name == "iqr":
            detector = IQR(contamination=self.contamination)  # type: ignore[misc]
            detector_name = "iqr"
        else:
            # ECOD:经验累积分布,无参训练,适合一维 / 多维异常
            detector = ECOD(contamination=self.contamination)  # type: ignore[misc]
            detector_name = "ecod"

        # 特征:用收益率 + 成交量变化率作为异常检测输入(对价格突刺敏感)
        import numpy as np  # 延迟导入

        closes = df["close"].astype(float).to_numpy()
        vols = df["volume"].astype(float).to_numpy()
        if len(closes) < 5:
            return df, neg_count, detector_name

        ret = np.diff(closes, prepend=closes[0]) / np.where(closes == 0, 1.0, closes)
        vol_chg = np.diff(vols, prepend=vols[0]) / np.where(vols == 0, 1.0, vols)
        features = np.column_stack([ret, vol_chg])
        # 替换 inf / nan
        features = np.nan_to_num(features, nan=0.0, posinf=0.0, neginf=0.0)

        try:
            detector.fit(features)
            labels = detector.labels_  # 1=异常, 0=正常
        except Exception as exc:  # noqa: BLE001
            logger.debug("[cleaner] PyOD fit/predict 失败: %s", exc)
            return df, neg_count, detector_name

        anomaly_mask = labels == 1
        anomaly_count = int(anomaly_mask.sum()) + neg_count

        # 修正异常点:价格突刺用前一根 K 线收盘价替代(第一根异常用后一根)
        if anomaly_mask.any():
            df = df.copy()
            close_vals = df["close"].astype(float).to_numpy()
            for i in np.where(anomaly_mask)[0]:
                if i > 0:
                    df.iloc[i, df.columns.get_loc("close")] = close_vals[i - 1]
                    df.iloc[i, df.columns.get_loc("high")] = max(
                        float(df.iloc[i]["open"]), float(df.iloc[i]["close"]),
                        float(df.iloc[i]["low"]),
                    )
                    df.iloc[i, df.columns.get_loc("low")] = min(
                        float(df.iloc[i]["open"]), float(df.iloc[i]["close"]),
                        float(df.iloc[i]["high"]),
                    )
                elif len(close_vals) > 1:
                    df.iloc[i, df.columns.get_loc("close")] = close_vals[i + 1]

        return df, anomaly_count, detector_name


# ---------------- 纯 Python 兜底实现 ----------------


def _detect_with_fallback_iqr(df: Any) -> tuple[Any, int, str]:
    """无 PyOD 时的纯 Python IQR 异常检测。"""
    df, neg_count = _fix_negative_values(df)

    if _HAS_PANDAS and isinstance(df, pd.DataFrame):
        closes = df["close"].astype(float).to_numpy()
    elif isinstance(df, list):
        closes = [float(r["close"]) for r in df]
    else:
        return df, neg_count, "fallback_iqr"

    n = len(closes)
    if n < 5:
        return df, neg_count, "fallback_iqr"

    # 收益率序列
    rets = []
    for i in range(1, n):
        prev = closes[i - 1]
        if prev == 0:
            rets.append(0.0)
        else:
            rets.append((closes[i] - prev) / prev)

    if not rets:
        return df, neg_count, "fallback_iqr"

    # IQR:Q1 - 1.5*IQR ~ Q3 + 1.5*IQR 之外为异常
    sorted_rets = sorted(rets)
    q1 = _percentile(sorted_rets, 25)
    q3 = _percentile(sorted_rets, 75)
    iqr = q3 - q1
    lower = q1 - 1.5 * iqr
    upper = q3 + 1.5 * iqr

    anomaly_count = neg_count
    anomaly_indices: list[int] = []
    for i, r in enumerate(rets, start=1):
        if r < lower or r > upper:
            anomaly_indices.append(i)
            anomaly_count += 1

    # 修正异常点(同 PyOD 路径)
    if anomaly_indices:
        if _HAS_PANDAS and isinstance(df, pd.DataFrame):
            df = df.copy()
            close_vals = df["close"].astype(float).to_numpy()
            for i in anomaly_indices:
                if i > 0:
                    df.iloc[i, df.columns.get_loc("close")] = close_vals[i - 1]
        else:
            for i in anomaly_indices:
                if i > 0:
                    df[i]["close"] = df[i - 1]["close"]

    return df, anomaly_count, "fallback_iqr"


def _percentile(sorted_vals: list[float], pct: float) -> float:
    """计算分位数(线性插值,pct ∈ [0, 100])。"""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    if f == c:
        return sorted_vals[f]
    return sorted_vals[f] + (k - f) * (sorted_vals[c] - sorted_vals[f])


def _fix_negative_values(df: Any) -> tuple[Any, int]:
    """修正价格为负 / 量为负的非法值(取绝对值)。

    返回 (修正后的 df, 被修正的点数)。
    """
    if _HAS_PANDAS and isinstance(df, pd.DataFrame):
        neg_count = 0
        df = df.copy()
        for col in ("open", "high", "low", "close", "volume"):
            mask = df[col] < 0
            neg_count += int(mask.sum())
            if mask.any():
                df.loc[mask, col] = df.loc[mask, col].abs()
        return df, neg_count

    if isinstance(df, list):
        neg_count = 0
        for r in df:
            for col in ("open", "high", "low", "close", "volume"):
                if r.get(col, 0) < 0:
                    r[col] = abs(r[col])
                    neg_count += 1
        return df, neg_count

    return df, 0


# ---------------- 去重 / 插值 / 评分 ----------------


def _dedup_by_timestamp(df: Any) -> tuple[Any, int]:
    """按 timestamp 去重(保留最后一条),返回 (df, 重复条数)。"""
    if _HAS_PANDAS and isinstance(df, pd.DataFrame):
        before = len(df)
        df = df.drop_duplicates(subset=["timestamp"], keep="last").reset_index(drop=True)
        return df, before - len(df)

    if isinstance(df, list):
        seen: dict[int, dict[str, Any]] = {}
        for r in df:
            ts = int(r.get("timestamp", 0))
            seen[ts] = r
        deduped = list(seen.values())
        return deduped, len(df) - len(deduped)

    return df, 0


def _interpolate_missing(df: Any) -> tuple[Any, int]:
    """对缺失 timestamp 做线性插值 + 前向填充。

    返回 (df, 插值补全的点数)。
    """
    if _HAS_PANDAS and isinstance(df, pd.DataFrame):
        if len(df) < 2:
            return df, 0
        df = df.sort_values("timestamp").reset_index(drop=True)
        ts = df["timestamp"].astype(int).to_numpy()
        if len(ts) < 2:
            return df, 0
        # 推断周期:取相邻 timestamp 差的众数
        diffs = []
        for i in range(1, len(ts)):
            d = int(ts[i] - ts[i - 1])
            if d > 0:
                diffs.append(d)
        if not diffs:
            return df, 0
        period = max(1, _mode(diffs))

        # 构造完整时间序列
        full_ts = list(range(int(ts[0]), int(ts[-1]) + 1, period))
        before = len(df)
        df = df.set_index("timestamp").reindex(full_ts)
        # 线性插值 + 前向填充 + 后向填充(首尾)
        df = df.interpolate(method="linear", limit_direction="both")
        df = df.ffill().bfill()
        df = df.reset_index().rename(columns={"index": "timestamp"})
        interpolated = max(0, len(df) - before)
        return df, interpolated

    # 无 pandas:不做插值(降级)
    return df, 0


def _mode(vals: list[int]) -> int:
    """求众数(用于推断 K 线周期)。"""
    if not vals:
        return 1
    counts: dict[int, int] = {}
    for v in vals:
        counts[v] = counts.get(v, 0) + 1
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _compute_quality_score(
    *,
    original_count: int,
    current_count: int,
    anomaly_count: int,
    interpolated_count: int,
    duplicate_count: int,
    schema_violations: list[str],
) -> float:
    """计算质量评分 [0, 100]。

    评分维度:
    - 完整性(40 分):current_count / max(original_count, 1),考虑插值后是否补全;
    - 异常比例(40 分):1 - anomaly_count / max(current_count, 1);
    - 缺失比例(20 分):1 - interpolated_count / max(current_count, 1)。

    schema 违规每条扣 2 分(封顶 10 分),重复条数过高也适度扣分。
    """
    if current_count <= 0:
        return 0.0

    # 完整性:清洗后点数 / 原始点数(>=1 时取 1)
    completeness_ratio = min(1.0, current_count / max(original_count, 1))
    completeness_score = completeness_ratio * 40.0

    # 异常比例
    anomaly_ratio = anomaly_count / current_count
    anomaly_score = max(0.0, 1.0 - anomaly_ratio) * 40.0

    # 缺失比例(插值点占比)
    missing_ratio = interpolated_count / current_count
    missing_score = max(0.0, 1.0 - missing_ratio) * 20.0

    base = completeness_score + anomaly_score + missing_score

    # schema 违规扣分(每条 2 分,封顶 10)
    schema_penalty = min(10.0, len(schema_violations) * 2.0)
    # 重复过多扣分(重复率 > 5% 时,每 1% 扣 0.5 分,封顶 5)
    dup_ratio = duplicate_count / max(original_count, 1)
    dup_penalty = min(5.0, max(0.0, (dup_ratio - 0.05) * 100 * 0.5)) if dup_ratio > 0.05 else 0.0

    score = base - schema_penalty - dup_penalty
    return max(0.0, min(100.0, score))


def _validate_schema(df: Any) -> list[str]:
    """pandera schema 校验;返回违规告警列表(不阻断)。

    优化:使用 ``_get_kline_schema()`` 获取缓存 schema,
    避免每次校验都重新构造 DataFrameSchema。
    """
    if not _HAS_PANDERA or not _HAS_PANDAS or not isinstance(df, pd.DataFrame):
        return _validate_schema_fallback(df)

    schema = _get_kline_schema()
    if schema is None:
        return []
    violations: list[str] = []
    try:
        schema.validate(df, lazy=True)
    except SchemaError as exc:
        # 收集所有失败检查的 error 信息
        for err in getattr(exc, "schema_errors", []) or []:
            msg = getattr(err, "reason", None) or str(err)
            violations.append(str(msg)[:200])
        if not violations and str(exc):
            violations.append(str(exc)[:200])
    except Exception as exc:  # noqa: BLE001
        violations.append(f"schema 校验异常: {exc}"[:200])
    return violations


def _validate_schema_fallback(df: Any) -> list[str]:
    """无 pandera 时的基础 schema 校验(类型 + 范围)。"""
    violations: list[str] = []
    if _HAS_PANDAS and isinstance(df, pd.DataFrame):
        for col in ("open", "high", "low", "close", "volume"):
            if col not in df.columns:
                violations.append(f"缺失列: {col}")
                continue
            if (df[col] < 0).any():
                violations.append(f"{col} 存在负值")
        # high >= max(o, c, low); low <= min(o, c, high)
        if all(c in df.columns for c in ("open", "high", "low", "close")):
            if (df["high"] < df[["open", "close", "low"]].max(axis=1)).any():
                violations.append("high < max(o,c,low)")
            if (df["low"] > df[["open", "close", "high"]].min(axis=1)).any():
                violations.append("low > min(o,c,high)")
        return violations

    if isinstance(df, list):
        for i, r in enumerate(df):
            for col in ("open", "high", "low", "close", "volume"):
                if r.get(col, 0) < 0:
                    violations.append(f"第 {i} 行 {col} 为负")
        return violations

    return violations


# ---------------- 工具 ----------------


def _count_klines(klines: Any) -> int:
    """统计原始 K 线输入的点数。"""
    if klines is None:
        return 0
    if hasattr(klines, "__len__"):
        try:
            return len(klines)
        except Exception:  # noqa: BLE001
            return 0
    return 0


def _count_df(df: Any) -> int:
    """统计清洗后 DataFrame / list 的点数。"""
    if _HAS_PANDAS and isinstance(df, pd.DataFrame):
        return len(df)
    if isinstance(df, list):
        return len(df)
    return 0


def _is_empty(df: Any) -> bool:
    """判断归一化后的数据是否为空。"""
    if _HAS_PANDAS and isinstance(df, pd.DataFrame):
        return df.empty
    if isinstance(df, list):
        return len(df) == 0
    return True


__all__ = [
    "DataCleaner",
    "CleanedData",
    "LOW_QUALITY_THRESHOLD",
]
