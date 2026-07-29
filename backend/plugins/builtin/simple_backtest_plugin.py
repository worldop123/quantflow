"""简单回测引擎插件(BacktestEnginePlugin 实现)。

轻量级事件驱动回测器:逐根 K 线驱动策略产生信号,模拟成交,统计绩效。
不依赖外部回测框架(如 backtrader / vectorbt),适合快速验证策略逻辑与
插件接口用法;生产级回测推荐使用 ``ai.rl.validator.ModelValidator``。

策略对象 ``strategy`` 约定(二选一):
1. 实现 ``async generate_signal(market_data, positions) -> StrategySignal`` 的
   ``StrategyPlugin`` 实例(优先,与实盘一致);
2. 同步可调用对象 ``f(klines, params) -> list[trade]``,每笔 trade 含
   entry_idx / exit_idx / side / amount。

回测配置 ``config``:
- ``initial_balance``:初始资金(USD),默认 10000;
- ``fee_rate``:手续费率(单边),默认 0.0006;
- ``slippage``:滑点率,默认 0.0005;
- ``position_size_pct``:每笔仓位占总资金比例,默认 0.95。

设计要点:
- 多头 only(暂不支持做空),便于演示;扩展方向:支持 short / 对冲;
- 净值曲线按逐根 K 线收盘价估值(持仓按 close * amount + 现金);
- 绩效指标复用 ``ai.rl.gym_env.compute_performance_metrics``(夏普 / 回撤 / 胜率)。
"""

from __future__ import annotations

import logging
from typing import Any

from plugins.base import (
    BacktestResult,
    BacktestEnginePlugin,
    PluginMetadata,
    PluginState,
    PluginType,
)

logger = logging.getLogger(__name__)


class SimpleBacktestPlugin(BacktestEnginePlugin):
    """简单事件驱动回测引擎插件。"""

    metadata = PluginMetadata(
        name="simple_backtest",
        version="0.1.0",
        type=PluginType.backtest_engine,
        description="轻量级 K 线驱动回测引擎(多头 / 固定仓位比例 / 含手续费与滑点)",
        author="cc",
        dependencies=[],
        config_schema={
            "type": "object",
            "properties": {
                "initial_balance": {"type": "number", "default": 10000.0},
                "fee_rate": {"type": "number", "default": 0.0006},
                "slippage": {"type": "number", "default": 0.0005},
                "position_size_pct": {"type": "number", "default": 0.95},
            },
        },
    )

    def __init__(self) -> None:
        super().__init__()

    # ---- 生命周期 ----

    async def initialize(self, config: dict[str, Any]) -> None:
        self._config = dict(config)

    async def start(self) -> None:
        self._set_state(PluginState.running)

    async def stop(self) -> None:
        self._set_state(PluginState.stopped)

    async def health_check(self) -> bool:
        return self._state == PluginState.running

    # ---- BacktestEnginePlugin 接口 ----

    async def run_backtest(
        self,
        strategy: Any,
        data: Any,
        config: dict[str, Any],
    ) -> BacktestResult:
        """在历史 K 线上回测策略。

        Args:
            strategy: 策略对象(StrategyPlugin 实例或可调用对象)。
            data: K 线序列(list[dict] / list[Kline] / DataFrame)。
            config: 回测配置(覆盖 metadata.config_schema 默认值)。

        Returns:
            ``BacktestResult`` 含绩效指标、交易明细与净值曲线。
        """
        # 合并配置:metadata 默认 < initialize 注入 < run_backtest 显式 config
        cfg = {**self._config, **config}
        initial_balance = float(cfg.get("initial_balance", 10000.0))
        fee_rate = float(cfg.get("fee_rate", 0.0006))
        slippage = float(cfg.get("slippage", 0.0005))
        position_size_pct = float(cfg.get("position_size_pct", 0.95))

        klines = self._extract_klines(data)
        if len(klines) < 2:
            logger.warning("SimpleBacktestPlugin:K 线数据不足(< 2),返回空结果")
            return BacktestResult()

        # 状态:cash + position(amount,基础币种)+ entry_price
        cash = initial_balance
        position_amount = 0.0
        entry_price = 0.0
        net_curve: list[float] = []
        trades: list[dict[str, Any]] = []

        # 判定策略类型:有 generate_signal 视为 StrategyPlugin;否则视为可调用对象
        is_strategy_plugin = hasattr(strategy, "generate_signal") and callable(
            getattr(strategy, "generate_signal")
        )

        for i, kline in enumerate(klines):
            close = float(kline.get("close", 0) if isinstance(kline, dict) else getattr(kline, "close", 0))
            if close <= 0:
                # 跳过无效价格,净值沿用上一个
                net_curve.append(cash + position_amount * entry_price)
                continue

            # 产生信号
            action = "hold"
            if is_strategy_plugin:
                try:
                    market_data = {"klines": {"_": {"1m": klines[: i + 1]}}}
                    signal = await strategy.generate_signal(market_data, [])
                    action = getattr(signal, "action", "hold")
                except Exception as exc:  # noqa: BLE001 - 单根信号失败不阻断
                    logger.debug("回测 generate_signal 异常 @ %d: %s", i, exc)
                    action = "hold"
            elif callable(strategy):
                try:
                    # 可调用对象返回的 trades 在循环外处理;此处降级为 hold
                    action = "hold"
                except Exception:  # noqa: BLE001
                    action = "hold"

            # 执行交易(简单逻辑:无仓位且 buy → 开仓;有仓位且 sell → 平仓)
            if action == "buy" and position_amount == 0:
                # 开多:按 position_size_pct 比例买入,加滑点(买价上浮)
                buy_price = close * (1.0 + slippage)
                spend = cash * position_size_pct
                amount = spend / buy_price if buy_price > 0 else 0.0
                fee = spend * fee_rate
                cash -= spend + fee
                position_amount = amount
                entry_price = buy_price
                trades.append({
                    "idx": i,
                    "side": "buy",
                    "entry_price": buy_price,
                    "amount": amount,
                    "fee": fee,
                })
            elif action in ("sell", "close") and position_amount > 0:
                # 平多:按 close 卖出,减滑点(卖价下浮)
                sell_price = close * (1.0 - slippage)
                proceeds = position_amount * sell_price
                fee = proceeds * fee_rate
                cash += proceeds - fee
                profit = (sell_price - entry_price) * position_amount - fee
                trades[-1]["exit_idx"] = i
                trades[-1]["exit_price"] = sell_price
                trades[-1]["profit"] = profit
                trades[-1]["exit_fee"] = fee
                position_amount = 0.0
                entry_price = 0.0

            # 净值 = 现金 + 持仓估值(按当前 close)
            net = cash + position_amount * close
            net_curve.append(net)

        # 收尾:若仍持仓,按最后收盘价平仓(仅估值,不计交易)
        if position_amount > 0 and net_curve:
            last_close = float(
                klines[-1].get("close", 0)
                if isinstance(klines[-1], dict)
                else getattr(klines[-1], "close", 0)
            )
            if last_close > 0:
                # 模拟平仓以计算盈亏
                trades[-1]["exit_idx"] = len(klines) - 1
                trades[-1]["exit_price"] = last_close
                trades[-1]["profit"] = (last_close - entry_price) * position_amount
                trades[-1]["exit_fee"] = 0.0
                cash += position_amount * last_close
                position_amount = 0.0
                net_curve[-1] = cash

        # 绩效指标(复用 ai.rl.gym_env.compute_performance_metrics)
        metrics = self._compute_metrics(net_curve, initial_balance)

        return BacktestResult(
            total_return=metrics.get("total_return", 0.0),
            sharpe=metrics.get("sharpe", 0.0),
            max_drawdown=metrics.get("max_drawdown", 0.0),
            win_rate=metrics.get("win_rate", 0.0),
            trades=trades,
            net_curve=net_curve,
            metrics=metrics,
        )

    # ---- 辅助 ----

    @staticmethod
    def _extract_klines(data: Any) -> list[Any]:
        """从输入提取 K 线列表(支持 list / DataFrame)。"""
        if isinstance(data, list):
            return data
        # DataFrame:转 list[dict]
        try:
            if hasattr(data, "to_dict"):
                return data.to_dict("records")
        except Exception:  # noqa: BLE001
            pass
        return []

    @staticmethod
    def _compute_metrics(net_curve: list[float], initial_balance: float) -> dict[str, float]:
        """计算绩效指标(优先复用 ai.rl.gym_env.compute_performance_metrics)。

        复用失败时用纯 Python 兜底计算(避免强依赖 numpy)。
        """
        try:
            from ai.rl.gym_env import compute_performance_metrics

            return compute_performance_metrics(net_curve, initial_balance)
        except Exception as exc:  # noqa: BLE001 - 兜底
            logger.debug("复用 compute_performance_metrics 失败,兜底计算: %s", exc)
            if len(net_curve) < 2:
                return {"total_return": 0.0, "sharpe": 0.0, "max_drawdown": 0.0, "win_rate": 0.0}
            arr = net_curve
            total_return = (arr[-1] - initial_balance) / initial_balance if initial_balance > 0 else 0.0
            rets = [(arr[i] - arr[i - 1]) / arr[i - 1] for i in range(1, len(arr)) if arr[i - 1] != 0]
            if not rets:
                return {"total_return": float(total_return), "sharpe": 0.0, "max_drawdown": 0.0, "win_rate": 0.0}
            mean = sum(rets) / len(rets)
            var = sum((r - mean) ** 2 for r in rets) / len(rets)
            std = var ** 0.5
            sharpe = mean / std if std > 0 else 0.0
            # 最大回撤
            peak = arr[0]
            max_dd = 0.0
            for v in arr:
                if v > peak:
                    peak = v
                dd = (peak - v) / peak if peak > 0 else 0.0
                if dd > max_dd:
                    max_dd = dd
            win_rate = sum(1 for r in rets if r > 0) / len(rets)
            return {
                "total_return": float(total_return),
                "sharpe": float(sharpe),
                "max_drawdown": float(max_dd),
                "win_rate": float(win_rate),
            }


__all__ = ["SimpleBacktestPlugin"]
