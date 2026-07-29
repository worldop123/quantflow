"""自研加密货币交易 gymnasium 环境(16.1)。

将「行情 → 状态 / 动作 / 奖励」建模为 ``gymnasium.Env``,供 stable-baselines3
PPO / SAC 在线训练。回测撮合在 ``step`` 内部用**真实历史 K 线**模拟(从
TimescaleDB ``kline_records`` 拉取,或经 CCXT ``fetch_ohlcv`` 回填),非 mock。

- 状态:窗口 K 线(归一化 OHLCV)+ 技术指标(RSI / MACD / ATR / 布林位置 /
  均线差)+ 持仓比例 + 账户净值,拼接为归一化 float 向量;
- 动作:默认连续 ``Box(-1, 1)``(目标仓位比例,负=做空 正=做多,0=平仓);
  ``action_mode="discrete"`` 时为 ``Discrete(3)``(0=平仓 / 1=做多 / 2=做空);
- 奖励:风险调整收益 = 单步收益率 - λ * 回撤惩罚 - 手续费,支持多步累积。

gymnasium 的 ``Env`` 为同步接口,故历史 K 线在构造前异步拉取好后注入;
``create`` / ``load_klines_from_db`` / ``fetch_klines_from_ccxt`` 提供异步数据加载。
"""

from __future__ import annotations

import logging
from typing import Any, Sequence

import numpy as np
from gymnasium import Env, spaces
from sqlalchemy import select

from ai.rules.base_strategy import BaseStrategy
from common.db import AsyncSessionLocal
from common.models import KlineRecord

logger = logging.getLogger(__name__)

# 默认超参
DEFAULT_WINDOW: int = 20  # 状态回看窗口(K 线根数)
DEFAULT_FEE_RATE: float = 0.0006  # 单边手续费率(0.06%)
DEFAULT_DD_LAMBDA: float = 0.5  # 回撤惩罚系数 λ
DEFAULT_MAX_POSITION: float = 1.0  # 最大仓位比例(1.0 = 满仓)
DEFAULT_INITIAL_BALANCE: float = 10_000.0  # 初始资金(USDT)

# 指标特征数(与 ``_indicator_features`` 输出一致)
_INDICATOR_DIM: int = 5


# ---------------- 数据加载(异步,真实历史 K 线) ----------------


async def load_klines_from_db(
    exchange: str, symbol: str, timeframe: str, limit: int
) -> list[list[float]]:
    """从 TimescaleDB ``kline_records`` 读取真实历史 K 线(按 open_time 正序)。

    返回 ``[[open_time, o, h, l, c, v], ...]``(与 ccxt ohlcv 一致)。
    DB 不可用或无数据时返回空列表(调用方决定是否回退 CCXT)。
    """
    if limit <= 0:
        return []
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(KlineRecord)
                .where(
                    KlineRecord.exchange == exchange,
                    KlineRecord.symbol == symbol,
                    KlineRecord.timeframe == timeframe,
                )
                .order_by(KlineRecord.open_time.desc())
                .limit(limit)
            )
            rows = list(result.scalars().all())
    except Exception as exc:  # noqa: BLE001 - DB 不可用降级为空
        logger.warning("[gym_env] 读取 DB K 线失败 %s %s: %s", exchange, symbol, exc)
        return []
    rows.reverse()
    return [
        [r.open_time, float(r.open), float(r.high), float(r.low), float(r.close), float(r.volume)]
        for r in rows
    ]


async def fetch_klines_from_ccxt(
    exchange_id: str,
    symbol: str,
    timeframe: str,
    limit: int,
    is_testnet: bool = False,
) -> list[list[float]]:
    """经 CCXT ``fetch_ohlcv`` 拉取交易所真实历史 K 线(按时间正序)。

    用于 DB 无数据时回填或离线训练。返回 ``[[ts, o, h, l, c, v], ...]``。
    """
    import ccxt.async_support as ccxt  # 延迟导入,避免模块加载期强依赖

    exchange_cls = getattr(ccxt, exchange_id, None)
    if exchange_cls is None:
        raise ValueError(f"ccxt 不支持交易所: {exchange_id}")
    ex = exchange_cls({"enableRateLimit": True})
    if is_testnet and hasattr(ex, "set_sandbox_mode"):
        ex.set_sandbox_mode(True)
    try:
        ohlcv = await ex.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
    finally:
        await ex.close()
    # ccxt ohlcv = [ts, o, h, l, c, v]
    return [[float(x) for x in row] for row in ohlcv]


# ---------------- 环境 ----------------


class CryptoTradingEnv(Env):
    """加密货币交易环境(单资产,支持做多 / 做空 / 平仓)。

    Args:
        klines: 真实历史 K 线序列 ``[[open_time, o, h, l, c, v], ...]``(时间正序)。
        initial_balance: 初始资金(USDT)。
        window: 状态回看窗口(K 线根数)。
        fee_rate: 单边手续费率。
        dd_lambda: 回撤惩罚系数 λ(reward = return - λ * drawdown)。
        max_position: 最大仓位比例(1.0 = 满仓)。
        action_mode: ``"continuous"``(连续仓位比例)或 ``"discrete"``(三离散动作)。
        symbol: 交易对标识(仅用于渲染 / 日志)。

    Note:
        撮合为简化模型:用每根 K 线的 ``close`` 作为撮合价与估值价,忽略滑点 /
        资金费 / 保证金细节,适合策略寻优与 RL 训练;实盘执行由 TraderEngine 负责。
    """

    metadata = {"render_modes": ["human"]}

    def __init__(
        self,
        klines: Sequence[Sequence[float]],
        *,
        initial_balance: float = DEFAULT_INITIAL_BALANCE,
        window: int = DEFAULT_WINDOW,
        fee_rate: float = DEFAULT_FEE_RATE,
        dd_lambda: float = DEFAULT_DD_LAMBDA,
        max_position: float = DEFAULT_MAX_POSITION,
        action_mode: str = "continuous",
        symbol: str = "",
    ) -> None:
        super().__init__()
        if len(klines) < window + 2:
            raise ValueError(
                f"K 线数据不足:需 >= {window + 2} 根,实际 {len(klines)}"
            )
        self._klines: np.ndarray = np.asarray(
            [[float(x) for x in row[:6]] for row in klines], dtype=np.float64
        )
        self._n: int = len(self._klines)
        self._window: int = int(window)
        self._initial_balance: float = float(initial_balance)
        self._fee_rate: float = float(fee_rate)
        self._dd_lambda: float = float(dd_lambda)
        self._max_position: float = float(max_position)
        self._action_mode: str = action_mode
        self._symbol: str = symbol

        # 观察维度 = 窗口 OHLCV(window*5)+ 指标(_INDICATOR_DIM)+ 持仓(1)+ 净值(1)
        self._obs_dim: int = self._window * 5 + _INDICATOR_DIM + 2

        # 动作空间
        if action_mode == "discrete":
            self.action_space: spaces.Space = spaces.Discrete(3)
        elif action_mode == "continuous":
            self.action_space = spaces.Box(
                low=-1.0, high=1.0, shape=(1,), dtype=np.float32
            )
        else:
            raise ValueError(f"未知 action_mode: {action_mode}")

        self.observation_space = spaces.Box(
            low=-np.inf, high=np.inf, shape=(self._obs_dim,), dtype=np.float32
        )

        # 运行态
        self._t: int = 0  # 当前 K 线索引(撮合价索引)
        self._cash: float = 0.0
        self._position: float = 0.0  # 基础币数量(带符号:正多负空)
        self._net_value: float = 0.0
        self._peak: float = 0.0
        self._total_fee: float = 0.0
        self._net_curve: list[float] = []  # 逐根净值(绩效统计用)

    # ---------------- gymnasium 接口 ----------------

    def reset(
        self, *, seed: int | None = None, options: dict[str, Any] | None = None
    ) -> tuple[np.ndarray, dict[str, Any]]:
        """重置环境到窗口起点。返回 ``(obs, info)``。"""
        super().reset(seed=seed)
        self._t = self._window
        self._cash = self._initial_balance
        self._position = 0.0
        self._net_value = self._initial_balance
        self._peak = self._initial_balance
        self._total_fee = 0.0
        self._net_curve = [self._initial_balance]
        return self._observe(), self._info()

    def step(
        self, action: Any
    ) -> tuple[np.ndarray, float, bool, bool, dict[str, Any]]:
        """推进一根 K 线:解析动作 → 撮合 → 估值 → 计算奖励。

        Returns:
            ``(obs, reward, terminated, truncated, info)``。
        """
        if self._t >= self._n - 1:
            # 已到末尾,强制终止
            return self._observe(), 0.0, True, False, self._info()

        price = float(self._klines[self._t][4])  # 当前 K 线 close
        if price <= 0:
            price = 1e-8  # 防御:极端脏数据

        net_prev = self._net_value
        target_weight = self._action_to_weight(action)

        # 撮合:从当前仓位调整到目标仓位
        target_qty = (target_weight * net_prev) / price
        delta_qty = target_qty - self._position
        # 现金变化:买入 delta>0 花现金,卖出 delta<0 收现金;再加手续费
        self._cash -= delta_qty * price
        fee = abs(delta_qty) * price * self._fee_rate
        self._cash -= fee
        self._total_fee += fee
        self._position = target_qty

        # 推进到下一根,按新 close 估值
        self._t += 1
        price_now = float(self._klines[self._t][4])
        if price_now <= 0:
            price_now = 1e-8
        self._net_value = self._cash + self._position * price_now

        # 更新峰值与回撤
        if self._net_value > self._peak:
            self._peak = self._net_value
        drawdown = (
            (self._peak - self._net_value) / self._peak
            if self._peak > 0
            else 0.0
        )

        # 奖励:风险调整收益 = 收益率 - λ*回撤 - 手续费率
        ret = (self._net_value - net_prev) / net_prev if net_prev > 0 else 0.0
        fee_drag = fee / net_prev if net_prev > 0 else 0.0
        reward = ret - self._dd_lambda * drawdown - fee_drag

        self._net_curve.append(self._net_value)
        terminated = self._t >= self._n - 1
        truncated = False
        return self._observe(), float(reward), terminated, truncated, self._info()

    def render(self) -> None:  # noqa: D401
        """人类可读渲染(打印当前步 / 净值 / 仓位)。"""
        price = float(self._klines[self._t][4]) if self._t < self._n else 0.0
        print(
            f"[{self._symbol}] t={self._t}/{self._n} "
            f"price={price:.4f} net={self._net_value:.2f} "
            f"pos={self._position:.6f} peak={self._peak:.2f} "
            f"fee={self._total_fee:.2f}"
        )

    # ---------------- 异步构造 ----------------

    @classmethod
    async def create(
        cls,
        exchange: str,
        symbol: str,
        timeframe: str,
        limit: int = 1000,
        *,
        use_ccxt: bool = False,
        is_testnet: bool = False,
        **env_kwargs: Any,
    ) -> CryptoTradingEnv:
        """异步拉取真实历史 K 线并构造环境。

        默认从 TimescaleDB 读取;``use_ccxt=True`` 或 DB 无数据时回退到 CCXT
        ``fetch_ohlcv`` 拉取交易所真实历史。
        """
        klines: list[list[float]] = []
        if not use_ccxt:
            klines = await load_klines_from_db(exchange, symbol, timeframe, limit)
        if not klines:
            logger.info(
                "[gym_env] DB 无 K 线,回退 CCXT 拉取 %s %s %s", exchange, symbol, timeframe
            )
            klines = await fetch_klines_from_ccxt(
                exchange, symbol, timeframe, limit, is_testnet=is_testnet
            )
        env_kwargs.setdefault("symbol", symbol)
        return cls(klines, **env_kwargs)

    # ---------------- 内部:观察 / 动作 / 指标 ----------------

    def _observe(self) -> np.ndarray:
        """构造归一化观察向量。"""
        t = self._t
        w = self._window
        window = self._klines[t - w : t]  # 截至 t-1 的窗口(不含当前撮合 K 线)
        base = float(window[-1][4])  # 窗口最后一根 close 作为价格基准
        if base <= 0:
            base = 1e-8

        # 归一化 OHLCV:价格类 (x-base)/base,成交量 log1p/max 归一化
        vols = window[:, 5]
        max_vol = float(vols.max()) if vols.size else 1.0
        if max_vol <= 0:
            max_vol = 1.0
        feats: list[float] = []
        for row in window:
            o, h, l, c, v = row[1], row[2], row[3], row[4], row[5]
            feats.extend(
                [
                    (o - base) / base,
                    (h - base) / base,
                    (l - base) / base,
                    (c - base) / base,
                    float(np.log1p(v) / np.log1p(max_vol)) if max_vol > 0 else 0.0,
                ]
            )

        # 指标特征
        feats.extend(self._indicator_features(t))

        # 持仓比例(带符号)+ 净值归一化
        price_now = float(self._klines[t][4]) if t < self._n else base
        if price_now <= 0:
            price_now = base
        pos_value = self._position * price_now
        pos_ratio = pos_value / self._net_value if self._net_value != 0 else 0.0
        feats.append(float(np.clip(pos_ratio, -2.0, 2.0)))
        net_norm = (self._net_value - self._initial_balance) / self._initial_balance
        feats.append(float(np.clip(net_norm, -10.0, 10.0)))

        return np.asarray(feats, dtype=np.float32)

    def _indicator_features(self, t: int) -> list[float]:
        """计算当前窗口的技术指标特征(归一化)。"""
        closes = [float(self._klines[i][4]) for i in range(t)]
        highs = [float(self._klines[i][2]) for i in range(t)]
        lows = [float(self._klines[i][3]) for i in range(t)]
        base = closes[-1] if closes and closes[-1] > 0 else 1e-8

        rsi = BaseStrategy.rsi(closes, 14)
        rsi_norm = (rsi / 100.0 - 0.5) if rsi is not None else 0.0

        # MACD hist(用扩展序列计算的最后一个)
        macd_line, signal_line, hist = BaseStrategy.MACD(
            self._klines[:t].tolist(), fast=12, slow=26, signal=9
        )
        macd_hist = hist[-1] if hist and hist[-1] is not None else 0.0
        macd_norm = macd_hist / base

        atr = BaseStrategy.atr(highs, lows, closes, 14)
        atr_norm = (atr / base) if atr is not None and atr > 0 else 0.0

        # 布林位置:(close - mid)/(upper - lower)
        upper, mid, lower = BaseStrategy.BOLL(self._klines[:t].tolist(), 20)
        u = upper[-1] if upper and upper[-1] is not None else None
        m = mid[-1] if mid and mid[-1] is not None else None
        lo = lower[-1] if lower and lower[-1] is not None else None
        if u is not None and lo is not None and m is not None and (u - lo) > 0:
            boll_pos = (closes[-1] - m) / (u - lo)
        else:
            boll_pos = 0.0

        # 均线差:(ma_fast - ma_slow)/base
        ma_fast = BaseStrategy.sma(closes, 7)
        ma_slow = BaseStrategy.sma(closes, 25)
        ma_spread = (
            (ma_fast - ma_slow) / base
            if ma_fast is not None and ma_slow is not None
            else 0.0
        )

        return [
            float(np.clip(rsi_norm, -1.0, 1.0)),
            float(np.clip(macd_norm, -1.0, 1.0)),
            float(np.clip(atr_norm, -1.0, 1.0)),
            float(np.clip(boll_pos, -2.0, 2.0)),
            float(np.clip(ma_spread, -1.0, 1.0)),
        ]

    def _action_to_weight(self, action: Any) -> float:
        """将动作解析为目标仓位比例(带符号,裁剪到 [-max_position, max_position])。"""
        if self._action_mode == "discrete":
            # 0=平仓, 1=做多(满仓), 2=做空(满仓)
            a = int(action)
            if a == 1:
                w = self._max_position
            elif a == 2:
                w = -self._max_position
            else:
                w = 0.0
            return w
        # 连续:action 为 shape=(1,) 的数组,值域 [-1, 1]
        a = float(np.asarray(action).flatten()[0])
        return float(np.clip(a, -1.0, 1.0)) * self._max_position

    def _info(self) -> dict[str, Any]:
        """step / reset 返回的 info 字典(含绩效诊断字段)。"""
        price = float(self._klines[self._t][4]) if self._t < self._n else 0.0
        return {
            "step": self._t,
            "total_steps": self._n,
            "net_value": self._net_value,
            "cash": self._cash,
            "position": self._position,
            "price": price,
            "peak": self._peak,
            "total_fee": self._total_fee,
            "return_pct": (self._net_value - self._initial_balance) / self._initial_balance
            if self._initial_balance > 0
            else 0.0,
        }

    # ---------------- 绩效统计(供回测 / 验证复用) ----------------

    def performance_metrics(self) -> dict[str, float]:
        """计算当前回合的绩效指标:总收益 / 年化 / 夏普 / 最大回撤。

        基于逐根 K 线的净值序列估算;数据不足时对应字段返回 0.0。
        """
        # 基于本回合 step 期间记录的逐根净值曲线
        return compute_performance_metrics(self._net_curve, self._initial_balance)


def compute_performance_metrics(
    net_curve: list[float], initial_balance: float
) -> dict[str, float]:
    """从净值曲线计算收益 / 夏普 / 最大回撤等指标(纯函数,供复用)。

    Args:
        net_curve: 逐根 K 线的账户净值序列(时间正序)。
        initial_balance: 初始资金,用于收益率计算。
    """
    if not net_curve or len(net_curve) < 2:
        return {"total_return": 0.0, "sharpe": 0.0, "max_drawdown": 0.0, "win_rate": 0.0}
    arr = np.asarray(net_curve, dtype=np.float64)
    total_return = (arr[-1] - initial_balance) / initial_balance if initial_balance > 0 else 0.0
    # 逐根收益率
    rets = np.diff(arr) / arr[:-1]
    rets = rets[np.isfinite(rets)]
    if rets.size == 0 or rets.std() == 0:
        sharpe = 0.0
    else:
        # 夏普:均值 / 标准差(未年化,需调用方按周期年化)
        sharpe = float(rets.mean() / rets.std())
    # 最大回撤
    peak = np.maximum.accumulate(arr)
    drawdown = (peak - arr) / np.where(peak > 0, peak, 1.0)
    max_dd = float(drawdown.max()) if drawdown.size else 0.0
    win_rate = float((rets > 0).sum() / rets.size) if rets.size else 0.0
    return {
        "total_return": float(total_return),
        "sharpe": sharpe,
        "max_drawdown": max_dd,
        "win_rate": win_rate,
    }
