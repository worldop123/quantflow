"""回测策略抽象基类与指标计算辅助。

设计目标(GI-2 阶段 2.1):
- **职责单一**:回测策略只生成 entries/exits 布尔信号(供 vectorbt from_signals
  或事件驱动回测消费),不管理仓位/止盈止损(由回测引擎统一仿真)。
- **与实盘策略区分**:`ai/rules/base_strategy.py` 的 `BaseStrategy` 返回
  `StrategySignal`(含 action/side/amount/take_profit/stop_loss),由 TraderEngine
  消费后叠加 AI 决策与风控再下单;本模块的 `BacktestStrategy` 只产出纯信号。
- **指标计算集中**:RSI/SMA/Bollinger 优先用 pandas-ta(`pandas_ta_enabled=True`),
  降级到纯 Python 实现(与 `BaseStrategy` 算法一致),避免各策略重复实现。
- **零硬编码**:策略参数默认值由 config 注入或 config_schema 声明,不在代码内写死。

依据:
- 参考文档库/vectorbt.md 第 1.3 节(from_signals 模式消费布尔 entries/exits)
- 参考文档库/pandas-ta.md 第 3 节(RSI/SMA/BBANDS 签名与输出列名)
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any

from common.config import settings

logger = logging.getLogger(__name__)

# pandas-ta 惰性导入:未安装或开关关闭时降级到纯 Python
_HAS_PANDAS_TA = False
try:
    if settings.pandas_ta_enabled:
        import pandas as pd  # noqa: F401
        import pandas_ta as ta  # type: ignore[import-untyped]

        _HAS_PANDAS_TA = True
except ImportError:  # pragma: no cover - 环境降级路径
    ta = None  # type: ignore[assignment]
    pd = None  # type: ignore[assignment]


# ---------------- 回测策略抽象基类 ----------------


class BacktestStrategy(ABC):
    """回测策略抽象基类。

    子类需覆写:
    - ``name`` / ``description`` / ``category`` / ``config_schema``(类属性);
    - ``generate_signals(closes, params)``(返回 entries/exits 布尔列表)。

    信号语义:
    - ``entries[i]=True``:第 i 根 K 线入场(开多);
    - ``exits[i]=True``:第 i 根 K 线出场(平多);
    - 同一根 K 线不应同时为 True(由引擎处理冲突,策略无需保证)。

    config_schema 格式(JSON Schema 子集,供前端动态渲染表单):
    ::
        {
            "type": "object",
            "properties": {
                "period": {"type": "integer", "title": "周期", "default": 14, "minimum": 2},
                "oversold": {"type": "number", "title": "超卖阈值", "default": 30.0}
            }
        }
    """

    # ---- 策略元数据(子类覆写)----
    name: str = ""
    description: str = ""
    category: str = ""  # trend / mean_reversion / momentum / breakout
    config_schema: dict[str, Any] = {}

    @abstractmethod
    def generate_signals(
        self,
        closes: list[float],
        params: dict[str, Any],
    ) -> tuple[list[bool], list[bool]]:
        """生成 entries/exits 布尔信号。

        Args:
            closes: 收盘价序列(按时间正序)。
            params: 策略参数(已与默认值合并,子类直接取用)。

        Returns:
            (entries, exits):两个布尔列表,均与 ``closes`` 等长。
        """

    # ---- 元数据访问 ----

    def get_config_schema(self) -> dict[str, Any]:
        """返回策略参数 JSON Schema(供前端动态渲染表单 + 校验)。"""
        return self.config_schema

    def get_default_params(self) -> dict[str, Any]:
        """从 config_schema.properties 提取默认参数值。

        缺少 default 的参数不包含在返回值中(调用方应做 .get(key, fallback) 防御)。
        """
        props = self.config_schema.get("properties", {})
        return {
            key: meta.get("default")
            for key, meta in props.items()
            if isinstance(meta, dict) and "default" in meta
        }

    def get_info(self) -> dict[str, Any]:
        """返回策略完整信息(供 API /api/v1/backtest/strategies 响应)。"""
        return {
            "name": self.name,
            "description": self.description,
            "category": self.category,
            "config_schema": self.config_schema,
            "default_params": self.get_default_params(),
        }

    # ---- 指标计算辅助(优先 pandas-ta,降级纯 Python)----
    # 依据:参考文档库/pandas-ta.md 第 3 节

    @staticmethod
    def compute_rsi(closes: list[float], period: int = 14) -> list[float | None]:
        """计算 RSI 序列(Wilder 平滑)。

        优先用 ``pandas_ta.rsi(length=period)``;降级到纯 Python(与
        ``BaseStrategy.rsi`` / ``backtest/routes._compute_rsi_series`` 算法一致)。

        Returns:
            与 ``closes`` 等长的 RSI 列表;前 ``period`` 个为 None(数据不足)。
        """
        if not closes:
            return []
        if _HAS_PANDAS_TA:
            try:
                series = pd.Series(closes, dtype="float64")  # type: ignore[union-attr]
                rsi = ta.rsi(series, length=period)  # type: ignore[union-attr]
                return [None if _is_nan(v) else float(v) for v in rsi]
            except Exception as exc:  # noqa: BLE001 - pandas-ta 失败降级
                logger.debug("[backtest_strategy] pandas-ta RSI 失败,降级纯 Python: %s", exc)
        return _rsi_pure_python(closes, period)

    @staticmethod
    def compute_sma(closes: list[float], period: int = 20) -> list[float | None]:
        """计算 SMA 序列(简单移动平均)。

        优先用 ``pandas_ta.sma(length=period)``;降级纯 Python。

        Returns:
            与 ``closes`` 等长;前 ``period-1`` 个为 None。
        """
        if not closes:
            return []
        if _HAS_PANDAS_TA:
            try:
                series = pd.Series(closes, dtype="float64")  # type: ignore[union-attr]
                sma = ta.sma(series, length=period)  # type: ignore[union-attr]
                return [None if _is_nan(v) else float(v) for v in sma]
            except Exception as exc:  # noqa: BLE001
                logger.debug("[backtest_strategy] pandas-ta SMA 失败,降级纯 Python: %s", exc)
        return _sma_pure_python(closes, period)

    @staticmethod
    def compute_bbands(
        closes: list[float], period: int = 20, std_dev: float = 2.0
    ) -> tuple[list[float | None], list[float | None], list[float | None]]:
        """计算布林带(upper, middle, lower)。

        优先用 ``pandas_ta.bbands(length=period, std=std_dev, talib=False)``;
        降级纯 Python(中轨 SMA,上下轨 ± std_dev * 总体标准差)。

        注意:强制 ``talib=False`` 以避免 TA-Lib 后端导致跨环境结果漂移
        (依据:参考文档库/pandas-ta.md 第 6 节陷阱)。

        Returns:
            (upper, middle, lower),均与 ``closes`` 等长;前 ``period-1`` 个为 None。
        """
        if not closes:
            return [], [], []
        if _HAS_PANDAS_TA:
            try:
                series = pd.Series(closes, dtype="float64")  # type: ignore[union-attr]
                bb = ta.bbands(  # type: ignore[union-attr]
                    series, length=period, std=std_dev, talib=False
                )
                # pandas-ta 输出列名:BBU_{length}_{std} / BBM_{length}_{std} / BBL_{length}_{std}
                u_col = f"BBU_{period}_{std_dev:g}"
                m_col = f"BBM_{period}_{std_dev:g}"
                l_col = f"BBL_{period}_{std_dev:g}"
                upper = [None if _is_nan(v) else float(v) for v in bb[u_col]]
                middle = [None if _is_nan(v) else float(v) for v in bb[m_col]]
                lower = [None if _is_nan(v) else float(v) for v in bb[l_col]]
                return upper, middle, lower
            except Exception as exc:  # noqa: BLE001
                logger.debug("[backtest_strategy] pandas-ta BBANDS 失败,降级纯 Python: %s", exc)
        return _bbands_pure_python(closes, period, std_dev)


# ---------------- 纯 Python 指标实现(降级路径)----------------


def _is_nan(value: Any) -> bool:
    """判断值是否为 NaN(None 视为 NaN)。"""
    if value is None:
        return True
    try:
        f = float(value)
    except (TypeError, ValueError):
        return True
    return f != f  # NaN != NaN


def _rsi_pure_python(closes: list[float], period: int) -> list[float | None]:
    """Wilder RSI 纯 Python 实现(与 BaseStrategy.rsi / routes._compute_rsi_series 一致)。"""
    n = len(closes)
    rsi: list[float | None] = [None] * n
    if period <= 0 or n < period + 1:
        return rsi
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        change = closes[i] - closes[i - 1]
        if change >= 0:
            gains += change
        else:
            losses -= change
    avg_gain = gains / period
    avg_loss = losses / period
    rsi[period] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(period + 1, n):
        change = closes[i] - closes[i - 1]
        gain = change if change > 0 else 0.0
        loss = -change if change < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0:
            rsi[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            rsi[i] = 100.0 - 100.0 / (1.0 + rs)
    return rsi


def _sma_pure_python(closes: list[float], period: int) -> list[float | None]:
    """SMA 纯 Python 实现。"""
    n = len(closes)
    sma: list[float | None] = [None] * n
    if period <= 0 or n < period:
        return sma
    window_sum = sum(closes[:period])
    sma[period - 1] = window_sum / period
    for i in range(period, n):
        window_sum += closes[i] - closes[i - period]
        sma[i] = window_sum / period
    return sma


def _bbands_pure_python(
    closes: list[float], period: int, std_dev: float
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """布林带纯 Python 实现(中轨 SMA,上下轨 ± std_dev * 总体标准差)。"""
    n = len(closes)
    upper: list[float | None] = [None] * n
    middle: list[float | None] = [None] * n
    lower: list[float | None] = [None] * n
    if period <= 0 or n < period:
        return upper, middle, lower
    for i in range(period - 1, n):
        window = closes[i - period + 1 : i + 1]
        mean = sum(window) / period
        variance = sum((x - mean) ** 2 for x in window) / period
        std = variance ** 0.5
        middle[i] = mean
        upper[i] = mean + std_dev * std
        lower[i] = mean - std_dev * std
    return upper, middle, lower


__all__ = ["BacktestStrategy"]
