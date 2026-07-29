"""回测引擎:策略信号生成 + 仿真回测 + 绩效指标计算。

设计目标(GI-2 阶段 2.1):
- **统一入口**:`run_backtest(strategy, klines, params, ...)` 接收策略实例 + K 线,
  内部调用策略生成 entries/exits 信号,再仿真回测,返回净值曲线/交易明细/绩效指标。
- **双引擎**:优先 vectorbt 向量化回测(`vectorbt_enabled=True` 且可导入);
  降级到事件驱动回测(纯 Python,与 ``backtest/routes._run_rsi_backtest`` 同源逻辑)。
  当前环境 vectorbt 1.0.0 与项目 ``backend/telegram`` 包命名冲突,自动降级事件驱动。
- **与 routes.py 对齐**:返回结构(equity_curve/trades/metrics/klines_count)与
  ``BacktestRunResponse`` 兼容,GI-2.2 重构 routes.py 时可直接调用本引擎。

依据:
- 参考文档库/vectorbt.md 第 2.1 节(Portfolio.from_signals 消费 entries/exits)
- 事件驱动回测逻辑源自 backtest/routes.py 的 _run_rsi_backtest(已验证)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from backtest.strategies.base import BacktestStrategy
from common.config import settings
from common.performance import compute_metrics
from common.timeframes import periods_per_year

logger = logging.getLogger(__name__)

# vectorbt 惰性导入:未安装 / 与项目 telegram 包冲突 / 开关关闭时降级到事件驱动
_vbt = None
_vbt_checked = False


def _try_import_vectorbt() -> Any:
    """惰性导入 vectorbt(仅尝试一次,失败后缓存结果避免重复尝试)。

    降级场景(均返回 None,触发事件驱动回测):
    - ``settings.vectorbt_enabled=False``;
    - vectorbt 未安装;
    - vectorbt 导入失败(如与项目 ``backend/telegram`` 包命名冲突)。
    """
    global _vbt, _vbt_checked
    if _vbt_checked:
        return _vbt
    _vbt_checked = True
    if not settings.vectorbt_enabled:
        logger.info("[backtest_engine] vectorbt 已在 config 中禁用,使用事件驱动回测")
        return None
    try:
        import vectorbt as vbt  # type: ignore[import-untyped]

        _vbt = vbt
        logger.info("[backtest_engine] vectorbt %s 已加载,启用向量化回测", getattr(vbt, "__version__", "?"))
    except ImportError as exc:
        logger.info("[backtest_engine] vectorbt 不可用,降级事件驱动回测: %s", exc)
        _vbt = None
    except Exception as exc:  # noqa: BLE001 - telegram 命名冲突等非 ImportError 也降级
        logger.warning("[backtest_engine] vectorbt 导入异常,降级事件驱动回测: %s", exc)
        _vbt = None
    return _vbt


# ---------------- 回测结果 ----------------


@dataclass
class BacktestResult:
    """回测结果(与 routes.py BacktestRunResponse 结构对齐)。

    Attributes:
        equity_curve: 净值曲线,[{timestamp, equity}, ...]。
        trades: 已平仓交易明细,[{entry_time, exit_time, side, entry_price, exit_price, amount, pnl, pnl_pct}, ...]。
        metrics: 绩效指标,{total_return, annual_return, sharpe, max_drawdown, win_rate, total_trades, profit_factor}。
        klines_count: 参与回测的 K 线数量。
        engine: 使用的引擎标识("vectorbt" | "event_driven")。
    """

    equity_curve: list[dict[str, Any]] = field(default_factory=list)
    trades: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    klines_count: int = 0
    engine: str = "event_driven"


# ---------------- 回测引擎 ----------------


class BacktestEngine:
    """回测引擎(策略信号 + 仿真 + 指标)。"""

    def run_backtest(
        self,
        strategy: BacktestStrategy,
        klines: list[dict[str, Any]],
        params: dict[str, Any],
        *,
        initial_balance: float | None = None,
        fee_rate: float | None = None,
        slippage: float | None = None,
        position_size_pct: float | None = None,
        timeframe: str = "1d",
    ) -> BacktestResult:
        """执行回测:策略生成信号 -> 仿真 -> 指标计算。

        Args:
            strategy: 回测策略实例(实现 generate_signals)。
            klines: K 线列表,每项含 open_time/open/high/low/close/volume。
            params: 策略参数(已与默认值合并)。
            initial_balance/fee_rate/slippage/position_size_pct: 回测参数,
                None 时从 config 注入(零硬编码)。
            timeframe: 时间周期(用于年化系数推导)。

        Returns:
            BacktestResult;无 K 线数据时返回空结果。
        """
        # 参数从 config 注入(零硬编码)
        if initial_balance is None:
            initial_balance = settings.backtest_default_initial_balance
        if fee_rate is None:
            fee_rate = settings.backtest_default_fee_rate
        if slippage is None:
            slippage = settings.backtest_default_slippage
        if position_size_pct is None:
            position_size_pct = settings.backtest_default_position_size_pct

        if not klines:
            return BacktestResult(klines_count=0, engine="event_driven")

        closes = [float(k["close"]) for k in klines]
        timestamps = [int(k["open_time"]) for k in klines]

        # 策略生成 entries/exits 信号
        entries, exits = strategy.generate_signals(closes, params)
        # 防御:信号长度与 K 线对齐(策略应保证,此处兜底)
        entries = _align_signals(entries, len(closes))
        exits = _align_signals(exits, len(closes))

        # 选择引擎:vectorbt 优先,降级事件驱动
        vbt = _try_import_vectorbt()
        if vbt is not None:
            try:
                equity_curve, trades = _run_vectorbt(
                    vbt, closes, timestamps, entries, exits,
                    initial_balance, fee_rate, slippage, position_size_pct, timeframe,
                )
                engine = "vectorbt"
            except Exception as exc:  # noqa: BLE001 - vectorbt 调用失败降级
                logger.warning("[backtest_engine] vectorbt 回测失败,降级事件驱动: %s", exc)
                equity_curve, trades = _run_event_driven(
                    closes, timestamps, entries, exits,
                    initial_balance, fee_rate, slippage, position_size_pct,
                )
                engine = "event_driven"
        else:
            equity_curve, trades = _run_event_driven(
                closes, timestamps, entries, exits,
                initial_balance, fee_rate, slippage, position_size_pct,
            )
            engine = "event_driven"

        metrics = _compute_backtest_metrics(equity_curve, trades, timeframe)
        return BacktestResult(
            equity_curve=equity_curve,
            trades=trades,
            metrics=metrics,
            klines_count=len(klines),
            engine=engine,
        )


# ---------------- 事件驱动回测(纯 Python,降级路径)----------------


def _align_signals(signals: list[bool], length: int) -> list[bool]:
    """对齐信号长度到 ``length``(不足补 False,超出截断)。"""
    if len(signals) >= length:
        return list(signals[:length])
    return list(signals) + [False] * (length - len(signals))


def _run_event_driven(
    closes: list[float],
    timestamps: list[int],
    entries: list[bool],
    exits: list[bool],
    initial_balance: float,
    fee_rate: float,
    slippage: float,
    position_size_pct: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """事件驱动回测(多头):entries=True 买入,exits=True 卖出。

    逐根 K 线驱动,按 position_size_pct 比例开仓,含手续费与滑点。
    收尾仍持仓时按最后收盘价平仓。逻辑与 routes._run_rsi_backtest 同源。
    """
    cash = float(initial_balance)
    position_amount = 0.0
    entry_price = 0.0
    entry_fee = 0.0
    equity_curve: list[dict[str, Any]] = []
    open_trade: dict[str, Any] | None = None
    trades: list[dict[str, Any]] = []

    for i, close in enumerate(closes):
        if entries[i] and position_amount == 0:
            cash, position_amount, entry_price, entry_fee, open_trade = _open_position(
                cash, close, slippage, fee_rate, position_size_pct, timestamps[i]
            )
        elif exits[i] and position_amount > 0 and open_trade is not None:
            cash, position_amount, open_trade = _close_position(
                cash, position_amount, entry_price, entry_fee, close, slippage,
                fee_rate, timestamps[i], open_trade, trades,
            )

        equity = cash + position_amount * close
        equity_curve.append({"timestamp": timestamps[i], "equity": equity})

    # 收尾:仍持仓则按最后收盘价平仓
    if position_amount > 0 and open_trade is not None and equity_curve:
        last_close = closes[-1]
        cash, position_amount, open_trade = _close_position(
            cash, position_amount, entry_price, entry_fee, last_close, slippage,
            fee_rate, timestamps[-1], open_trade, trades,
        )
        equity_curve[-1]["equity"] = cash

    return equity_curve, trades


def _open_position(
    cash: float,
    close: float,
    slippage: float,
    fee_rate: float,
    position_size_pct: float,
    timestamp: int,
) -> tuple[float, float, float, float, dict[str, Any]]:
    """开多仓,返回更新后的 (cash, amount, entry_price, entry_fee, open_trade)。"""
    buy_price = close * (1.0 + slippage)
    spend = cash * position_size_pct
    amount = spend / buy_price if buy_price > 0 else 0.0
    fee = spend * fee_rate
    cash -= spend + fee
    open_trade = {"entry_time": timestamp, "entry_price": buy_price, "amount": amount, "entry_fee": fee}
    return cash, amount, buy_price, fee, open_trade


def _close_position(
    cash: float,
    amount: float,
    entry_price: float,
    entry_fee: float,
    close: float,
    slippage: float,
    fee_rate: float,
    timestamp: int,
    open_trade: dict[str, Any],
    trades: list[dict[str, Any]],
) -> tuple[float, float, dict[str, Any] | None]:
    """平仓并记录交易,返回更新后的 (cash, amount=0, open_trade=None)。"""
    sell_price = close * (1.0 - slippage)
    proceeds = amount * sell_price
    sell_fee = proceeds * fee_rate
    cash += proceeds - sell_fee
    cost = entry_price * amount
    pnl = (sell_price - entry_price) * amount - sell_fee - entry_fee
    pnl_pct = pnl / cost if cost > 0 else 0.0
    trades.append({
        "entry_time": open_trade["entry_time"],
        "exit_time": timestamp,
        "side": "long",
        "entry_price": entry_price,
        "exit_price": sell_price,
        "amount": amount,
        "pnl": pnl,
        "pnl_pct": pnl_pct,
    })
    return cash, 0.0, None


# ---------------- vectorbt 向量化回测(未来启用路径)----------------


def _run_vectorbt(
    vbt: Any,
    closes: list[float],
    timestamps: list[int],
    entries: list[bool],
    exits: list[bool],
    initial_balance: float,
    fee_rate: float,
    slippage: float,
    position_size_pct: float,
    timeframe: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """vectorbt 向量化回测(依据参考文档库/vectorbt.md 第 2.1 节)。

    当前环境 vectorbt 因 telegram 命名冲突不可用,此函数为未来启用预留。
    API 以 vectorbt 0.26 为基准;若启用 1.0+ 需验证 from_signals 参数兼容性。
    """
    import pandas as pd  # 局部导入,避免模块级强依赖

    close = pd.Series(closes, dtype="float64")
    entries_s = pd.Series(entries, dtype=bool)
    exits_s = pd.Series(exits, dtype=bool)

    pf = vbt.Portfolio.from_signals(
        close,
        entries_s,
        exits_s,
        init_cash=initial_balance,
        fees=fee_rate,
        slippage=slippage,
        size=position_size_pct,
        size_type="percent",
        freq=timeframe,
    )

    # 净值曲线
    equity = pf.equity_curve()
    equity_curve = [
        {"timestamp": int(ts), "equity": float(val)}
        for ts, val in zip(equity.index, equity.values)
    ]

    # 交易明细(vectorbt trades -> 统一格式)
    trades: list[dict[str, Any]] = []
    trds = pf.trades.records_readable if hasattr(pf.trades, "records_readable") else pf.trades.records
    for t in trds.itertuples():
        trades.append({
            "entry_time": int(getattr(t, "EntryTimestamp", getattr(t, "entry_idx", 0))),
            "exit_time": int(getattr(t, "ExitTimestamp", getattr(t, "exit_idx", 0))),
            "side": "long",
            "entry_price": float(getattr(t, "AvgEntryPrice", getattr(t, "price", 0))),
            "exit_price": float(getattr(t, "AvgExitPrice", getattr(t, "price", 0))),
            "amount": float(getattr(t, "Size", getattr(t, "quantity", 0))),
            "pnl": float(getattr(t, "PnL", getattr(t, "pnl", 0))),
            "pnl_pct": float(getattr(t, "ReturnPct", getattr(t, "return_pct", 0))),
        })

    return equity_curve, trades


# ---------------- 绩效指标计算 ----------------


def _compute_backtest_metrics(
    equity_curve: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    timeframe: str,
) -> dict[str, Any]:
    """计算绩效指标(收益率序列 + 交易维度)。

    复用 ``common.performance.compute_metrics``(quantstats 优先,降级纯 Python)。
    """
    returns = _equity_to_returns(equity_curve)
    ann_factor = periods_per_year(timeframe)
    perf = compute_metrics(returns, periods_per_year=ann_factor)

    # 交易维度:胜率 / 总交易数 / 盈亏比
    total = len(trades)
    if total == 0:
        win_rate, profit_factor = 0.0, 0.0
    else:
        gross_profit = sum(_safe_float(t.get("pnl")) for t in trades if _safe_float(t.get("pnl")) > 0)
        gross_loss = -sum(_safe_float(t.get("pnl")) for t in trades if _safe_float(t.get("pnl")) < 0)
        wins = sum(1 for t in trades if _safe_float(t.get("pnl")) > 0)
        win_rate = wins / total
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else (999.0 if gross_profit > 0 else 0.0)

    return {
        "total_return": _safe_float(perf.get("total_return")),
        "annual_return": _safe_float(perf.get("annual_return")),
        "sharpe": _safe_float(perf.get("sharpe")),
        "max_drawdown": _safe_float(perf.get("max_drawdown")),
        "win_rate": win_rate,
        "total_trades": total,
        "profit_factor": profit_factor,
    }


def _equity_to_returns(equity_curve: list[dict[str, Any]]) -> list[float]:
    """从净值曲线计算逐根收益率序列。"""
    rets: list[float] = []
    for i in range(1, len(equity_curve)):
        prev = _safe_float(equity_curve[i - 1].get("equity"))
        cur = _safe_float(equity_curve[i].get("equity"))
        rets.append(0.0 if prev == 0 else (cur - prev) / prev)
    return rets


def _safe_float(v: Any) -> float:
    """归一化为有限浮点数(None / NaN / inf -> 0.0)。"""
    try:
        f = float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0
    if f != f or f in (float("inf"), float("-inf")):
        return 0.0
    return f


__all__ = ["BacktestEngine", "BacktestResult"]
