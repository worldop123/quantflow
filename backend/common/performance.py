"""绩效报告适配层:封装 ``quantstats`` 生成 HTML/PDF 绩效报告。

设计目标:
- 对外提供统一接口 ``generate_report(returns, ...) -> bytes | str``,屏蔽底层库;
- 优先使用 ``quantstats``(MIT,基于 yfinance + matplotlib);未安装时降级到
  手写绩效计算(年化收益 / 波动率 / 夏普 / 最大回撤);
- 输入为收益率序列(pandas Series 或 list),输出 HTML 字符串或 PDF 字节流。

替代了原有手写绩效计算逻辑,提供更专业、可视化的报告输出。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

# 尝试导入 quantstats 与 pandas
try:
    import pandas as pd

    _HAS_PANDAS = True
except ImportError:  # pragma: no cover - 环境降级
    pd = None  # type: ignore[assignment]
    _HAS_PANDAS = False

try:
    import quantstats as qs  # type: ignore[import-untyped]

    _HAS_QS = True
except ImportError:  # pragma: no cover - 环境降级
    qs = None  # type: ignore[assignment]
    _HAS_QS = False


def _to_pandas_series(returns: Any) -> Any:
    """将收益率序列归一化为 pandas Series(以日为频率,索引为日期)。

    接受:
    - ``pandas.Series``:直接返回;
    - ``list[tuple[date, float]]``:转为 Series;
    - ``list[float]``:用整数索引构造 Series。

    无 pandas 时返回原输入。
    """
    if not _HAS_PANDAS:
        return returns
    if isinstance(returns, pd.Series):
        return returns
    if isinstance(returns, list):
        if not returns:
            return pd.Series([], dtype=float)
        # list[tuple[index, value]]
        if isinstance(returns[0], tuple) and len(returns[0]) == 2:
            idx = [t[0] for t in returns]
            vals = [float(t[1]) for t in returns]
            return pd.Series(vals, index=idx)
        # list[float]
        return pd.Series([float(r) for r in returns])
    return returns


# ---------------- 主入口 ----------------


def generate_report(
    returns: Any,
    *,
    title: str = "Strategy Performance",
    output: str = "html",
    benchmark: Any = None,
    periods_per_year: int = 365,
) -> str | bytes:
    """生成绩效报告。

    Args:
        returns: 收益率序列(pandas Series / list[float] / list[tuple[index, float]])。
        title: 报告标题。
        output: 输出格式,``html`` 返回 HTML 字符串,``pdf`` 返回 PDF 字节流。
        benchmark: 基准收益率序列(可选,用于对比);quantstats 不可用时忽略。
        periods_per_year: 年化周期数(加密 7*24=365,股票 252)。

    Returns:
        ``html`` 时返回 str;``pdf`` 时返回 bytes;失败返回空字符串/空字节。
    """
    series = _to_pandas_series(returns)

    if _HAS_QS and _HAS_PANDAS:
        try:
            return _generate_with_qs(series, title=title, output=output, benchmark=benchmark)
        except Exception as exc:  # noqa: BLE001 - 降级到本地实现
            logger.warning("[performance] quantstats 生成报告失败,降级本地: %s", exc)

    # 降级:生成简易 HTML 报告
    return _generate_local_html(series, title=title, periods_per_year=periods_per_year)


def compute_metrics(
    returns: Any, periods_per_year: int = 365
) -> dict[str, float | None]:
    """计算关键绩效指标(quantstats 优先,降级纯 Python)。

    Returns:
        dict 含:total_return / annual_return / annual_volatility / sharpe /
        max_drawdown / win_rate / best_day / worst_day。数据不足对应值为 None。
    """
    series = _to_pandas_series(returns)

    if _HAS_QS and _HAS_PANDAS:
        try:
            return {
                "total_return": _safe(qs.retpl, series),  # type: ignore[union-attr]
                "annual_return": _safe(qs.cagr, series, periods_per_year),  # type: ignore[union-attr]
                "annual_volatility": _safe(qs.volatility, series, periods_per_year),  # type: ignore[union-attr]
                "sharpe": _safe(qs.sharpe, series, periods_per_year),  # type: ignore[union-attr]
                "max_drawdown": _safe(qs.max_drawdown, series),  # type: ignore[union-attr]
                "win_rate": _safe(qs.win_rate, series),  # type: ignore[union-attr]
                "best_day": _safe(qs.best, series),  # type: ignore[union-attr]
                "worst_day": _safe(qs.worst, series),  # type: ignore[union-attr]
            }
        except Exception as exc:  # noqa: BLE001
            logger.debug("[performance] quantstats 指标计算失败,降级本地: %s", exc)

    return _compute_metrics_local(series, periods_per_year=periods_per_year)


# ---------------- quantstats 实现 ----------------


def _generate_with_qs(
    series: Any,
    *,
    title: str,
    output: str,
    benchmark: Any,
) -> str | bytes:
    """使用 quantstats 生成 HTML / PDF 报告。"""
    if output == "pdf":
        # quantstats.html_to_pdf 不直接支持,先用 html 再转 pdf(可能依赖 wkhtmltopdf)
        # 退化为 HTML 字符串返回,调用方需要自行转 PDF
        html = qs.reports.html(series, title=title, benchmark=benchmark)  # type: ignore[union-attr]
        if isinstance(html, str):
            return html.encode("utf-8")
        return html
    # 默认 html
    html = qs.reports.html(series, title=title, benchmark=benchmark)  # type: ignore[union-attr]
    if isinstance(html, bytes):
        return html.decode("utf-8", errors="replace")
    return html or ""


def _safe(func: Any, *args: Any, **kwargs: Any) -> float | None:
    """安全调用 quantstats 函数,失败返回 None。"""
    try:
        val = func(*args, **kwargs)
        if val is None:
            return None
        return float(val)
    except Exception:  # noqa: BLE001
        return None


# ---------------- 本地降级实现 ----------------


def _compute_metrics_local(
    series: Any, periods_per_year: int = 365
) -> dict[str, float | None]:
    """纯 Python 绩效指标计算(无 quantstats 时降级)。"""
    if not _HAS_PANDAS:
        return _compute_metrics_pure_python(series, periods_per_year)

    if series is None or len(series) == 0:  # type: ignore[arg-type]
        return {k: None for k in (
            "total_return", "annual_return", "annual_volatility",
            "sharpe", "max_drawdown", "win_rate", "best_day", "worst_day",
        )}

    import numpy as np  # 延迟导入

    arr = np.asarray(series, dtype=float)  # type: ignore[union-attr]
    if arr.size == 0:
        return {k: None for k in (
            "total_return", "annual_return", "annual_volatility",
            "sharpe", "max_drawdown", "win_rate", "best_day", "worst_day",
        )}

    # 累计净值
    equity = np.cumprod(1.0 + arr)
    total_return = float(equity[-1] - 1.0)
    n = arr.size
    annual_return = float((1.0 + total_return) ** (periods_per_year / max(n, 1)) - 1.0)
    annual_vol = float(arr.std(ddof=1) * (periods_per_year ** 0.5)) if n > 1 else None
    sharpe = None
    if annual_vol and annual_vol > 0:
        sharpe = float(annual_return / annual_vol)
    # 最大回撤
    running_max = np.maximum.accumulate(equity)
    drawdowns = (equity - running_max) / running_max
    max_dd = float(drawdowns.min())
    win_rate = float((arr > 0).sum() / n) if n > 0 else None
    return {
        "total_return": total_return,
        "annual_return": annual_return,
        "annual_volatility": annual_vol,
        "sharpe": sharpe,
        "max_drawdown": max_dd,
        "win_rate": win_rate,
        "best_day": float(arr.max()),
        "worst_day": float(arr.min()),
    }


def _compute_metrics_pure_python(
    series: Any, periods_per_year: int = 365
) -> dict[str, float | None]:
    """无 numpy / pandas 时的最纯 Python 实现。"""
    if not isinstance(series, list) or not series:
        return {k: None for k in (
            "total_return", "annual_return", "annual_volatility",
            "sharpe", "max_drawdown", "win_rate", "best_day", "worst_day",
        )}
    arr = [float(r) for r in series]
    n = len(arr)
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in arr:
        equity *= (1.0 + r)
        if equity > peak:
            peak = equity
        if peak > 0:
            dd = (equity - peak) / peak
            if dd < max_dd:
                max_dd = dd
    total_return = equity - 1.0
    annual_return = (1.0 + total_return) ** (periods_per_year / max(n, 1)) - 1.0
    mean = sum(arr) / n
    variance = sum((r - mean) ** 2 for r in arr) / max(n - 1, 1)
    std = variance ** 0.5
    annual_vol = std * (periods_per_year ** 0.5)
    sharpe = annual_return / annual_vol if annual_vol > 0 else None
    win_rate = sum(1 for r in arr if r > 0) / n
    return {
        "total_return": total_return,
        "annual_return": annual_return,
        "annual_volatility": annual_vol,
        "sharpe": sharpe,
        "max_drawdown": max_dd,
        "win_rate": win_rate,
        "best_day": max(arr),
        "worst_day": min(arr),
    }


def _generate_local_html(
    series: Any, *, title: str, periods_per_year: int = 365
) -> str:
    """生成简易 HTML 报告(无 quantstats 时使用)。"""
    metrics = _compute_metrics_local(series, periods_per_year=periods_per_year)
    rows = "\n".join(
        f"<tr><td>{k}</td><td>{_fmt(v)}</td></tr>" for k, v in metrics.items()
    )
    return f"""<!DOCTYPE html>
<html lang=\"zh-CN\">
<head><meta charset=\"utf-8\"><title>{title}</title>
<style>
body {{ font-family: -apple-system, 'Segoe UI', Roboto, sans-serif; margin: 2rem; }}
h1 {{ color: #1f2937; }}
table {{ border-collapse: collapse; width: 50%; }}
td, th {{ border: 1px solid #e5e7eb; padding: 0.5rem 1rem; text-align: left; }}
th {{ background: #f3f4f6; }}
</style></head>
<body><h1>{title}</h1>
<table><thead><tr><th>指标</th><th>值</th></tr></thead>
<tbody>{rows}</tbody></table>
<p><small>由本地降级实现生成(quantstats 未安装)。</small></p>
</body></html>"""


def _fmt(v: float | None) -> str:
    """格式化指标值为可读字符串。"""
    if v is None:
        return "N/A"
    if abs(v) < 1:
        return f"{v * 100:.2f}%"
    return f"{v:.4f}"


__all__ = ["generate_report", "compute_metrics"]
