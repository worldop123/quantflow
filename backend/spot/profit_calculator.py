"""现货小利润校验器(Solo-009 / Solo-010 共建)。

设计目标:
- **零 mock**:无 API Key 或交易所费率不可达时,降级为 ``config`` 默认费率,
  绝不返回"看似盈利"的虚假结果。
- **保守估算**:净利润 = (卖出价 - 买入价) * amount - 双边手续费 - 双边滑点。
  其中:
  - 买入价 = 当前 ask(或 last + slippage);
  - 卖出价 = 当前 bid(或 last - slippage);
  - 双边手续费 = (buy_value + sell_value) * fee_rate(单边 taker 费率,默认 0.1%);
  - 双边滑点 = (buy_value + sell_value) * slippage_pct(默认 0.05%);
  - 净利润 > ``min_net_profit_usd`` 才执行卖出。
- **纯函数**:无副作用,可单测;策略调用方传入参数,函数返回 ``ProfitCheckResult``。

调用场景:
1. **现货低买高卖策略**(Solo-010):卖出信号产出前,先调用
   ``should_execute(...)`` 校验;不达标则降级为 hold 信号。
2. **现货交易员**(Solo-009 计划):订单提交前最终门控。

与 ccxt fees 对齐:ccxt ``exchange.fees`` 结构为 ``{"trading": {"taker": 0.001,
"maker": 0.0008}}`` 或 ``{"taker": 0.001, "maker": 0.0008}``。本模块对两种
结构均容错,缺失时回退到 ``settings.spot_default_taker_fee_rate``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from common.config import settings

logger = logging.getLogger(__name__)


# ---------------- 数据类 ----------------


@dataclass(frozen=True)
class FeeEstimate:
    """手续费估算结果。

    Attributes:
        taker_rate: 实际生效的 taker 费率(单边)。
        maker_rate: 实际生效的 maker 费率(单边)。
        source: 费率来源:``"ccxt"``(交易所返回)/ ``"config"``(默认值兜底)。
    """

    taker_rate: float
    maker_rate: float
    source: str = "config"


@dataclass(frozen=True)
class ProfitEstimate:
    """净利润估算明细(用于审计与日志)。

    Attributes:
        buy_price: 估算买入价(含滑点)。
        sell_price: 估算卖出价(含滑点)。
        amount: 交易数量(基础币种)。
        gross_profit: 毛利润 = (sell - buy) * amount。
        fee_cost: 双边手续费 = (buy_value + sell_value) * taker_rate。
        slippage_cost: 双边滑点 = (buy_value + sell_value) * slippage_pct。
        net_profit: 净利润 = gross_profit - fee_cost - slippage_cost。
        fee_estimate: 手续费率估算结果(含来源)。
    """

    buy_price: float
    sell_price: float
    amount: float
    gross_profit: float
    fee_cost: float
    slippage_cost: float
    net_profit: float
    fee_estimate: FeeEstimate


@dataclass
class ProfitCheckResult:
    """净利润校验结果。

    Attributes:
        should_execute: 是否应执行(True 表示净利润达标,False 应跳过)。
        estimate: 净利润估算明细(None 表示数据不足无法估算,默认放行)。
        reason: 校验结论的人类可读说明(落库审计)。
    """

    should_execute: bool
    estimate: ProfitEstimate | None = None
    reason: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


# ---------------- 费率解析 ----------------


def _extract_fee_rate(
    fees_obj: Any,
    side: str = "taker",
) -> float | None:
    """从 ccxt ``exchange.fees`` 对象提取指定 side 费率。

    ccxt 不同版本结构差异:
    - 旧版扁平:``{"taker": 0.001, "maker": 0.0008}``;
    - 新版嵌套:``{"trading": {"taker": 0.001, "maker": 0.0008}}``;
    - 部分交易所嵌套 ``{"spot": {"taker": ...}}``。

    Args:
        fees_obj: ccxt ``exchange.fees`` 原始对象(可能是 dict 或 None)。
        side: ``"taker"`` 或 ``"maker"``。

    Returns:
        费率(float);无法解析返回 None。
    """
    if not isinstance(fees_obj, dict):
        return None
    # 优先扁平结构
    if side in fees_obj and isinstance(fees_obj[side], (int, float)):
        return float(fees_obj[side])
    # 嵌套结构:trading / spot / swap / future
    for key in ("trading", "spot", "swap", "future"):
        sub = fees_obj.get(key)
        if isinstance(sub, dict) and side in sub and isinstance(sub[side], (int, float)):
            return float(sub[side])
    return None


def resolve_fee_rates(
    fees_obj: Any | None = None,
) -> FeeEstimate:
    """解析生效费率:ccxt 优先,缺失回退 config 默认值。

    Args:
        fees_obj: ccxt ``exchange.fees`` 对象;None 或解析失败时用 config 默认值。

    Returns:
        ``FeeEstimate``,含 taker_rate / maker_rate / source。
    """
    taker = _extract_fee_rate(fees_obj, "taker")
    maker = _extract_fee_rate(fees_obj, "maker")
    if taker is not None and maker is not None:
        return FeeEstimate(taker_rate=taker, maker_rate=maker, source="ccxt")
    # 部分交易所只暴露 taker;maker 缺失时回退到 taker(保守估算)
    if taker is not None:
        return FeeEstimate(
            taker_rate=taker, maker_rate=taker, source="ccxt"
        )
    return FeeEstimate(
        taker_rate=settings.spot_default_taker_fee_rate,
        maker_rate=settings.spot_default_maker_fee_rate,
        source="config",
    )


# ---------------- 净利润估算 ----------------


def estimate_net_profit(
    *,
    buy_price: float,
    sell_price: float,
    amount: float,
    fee_rate: float | None = None,
    slippage_pct: float | None = None,
    fees_obj: Any | None = None,
) -> ProfitEstimate:
    """估算现货一次完整买卖(买入→卖出)的扣费后净利润。

    净利润公式::
        gross = (sell_price - buy_price) * amount
        fee   = (buy_price + sell_price) * amount * fee_rate       # 双边
        slip   = (buy_price + sell_price) * amount * slippage_pct   # 双边
        net    = gross - fee - slip

    Args:
        buy_price: 估算买入价(已含买入滑点;调用方负责加滑点)。
        sell_price: 估算卖出价(已含卖出滑点;调用方负责减滑点)。
        amount: 交易数量(基础币种)。
        fee_rate: 单边手续费率;None 时从 ``fees_obj`` 解析或回退 config 默认。
        slippage_pct: 单边滑点比例;None 时用 ``settings.spot_slippage_estimate``。
        fees_obj: ccxt ``exchange.fees``;仅当 ``fee_rate`` 为 None 时使用。

    Returns:
        ``ProfitEstimate`` 含完整明细。
    """
    if amount <= 0:
        # 数量为 0 时所有金额均 0,避免无意义负值
        return ProfitEstimate(
            buy_price=buy_price,
            sell_price=sell_price,
            amount=0.0,
            gross_profit=0.0,
            fee_cost=0.0,
            slippage_cost=0.0,
            net_profit=0.0,
            fee_estimate=resolve_fee_rates(fees_obj),
        )

    # 费率解析:显式传入优先,其次 ccxt,最后 config 默认
    if fee_rate is not None:
        fee_est = FeeEstimate(
            taker_rate=float(fee_rate), maker_rate=float(fee_rate), source="explicit"
        )
    else:
        fee_est = resolve_fee_rates(fees_obj)
    slip = (
        float(slippage_pct)
        if slippage_pct is not None
        else settings.spot_slippage_estimate
    )

    gross = (sell_price - buy_price) * amount
    turnover = (buy_price + sell_price) * amount
    fee_cost = turnover * fee_est.taker_rate  # 双边均按 taker 保守估算
    slippage_cost = turnover * slip
    net = gross - fee_cost - slippage_cost
    return ProfitEstimate(
        buy_price=buy_price,
        sell_price=sell_price,
        amount=amount,
        gross_profit=gross,
        fee_cost=fee_cost,
        slippage_cost=slippage_cost,
        net_profit=net,
        fee_estimate=fee_est,
    )


# ---------------- 执行决策 ----------------


def should_execute(
    *,
    buy_price: float,
    sell_price: float,
    amount: float,
    min_net_profit_usd: float | None = None,
    fee_rate: float | None = None,
    slippage_pct: float | None = None,
    fees_obj: Any | None = None,
    enabled: bool | None = None,
) -> ProfitCheckResult:
    """判定现货卖出是否应执行(扣费后净利润 > 阈值)。

    Args:
        buy_price: 仓位估算买入价(常用 entry_price 或当前 ask + 滑点)。
        sell_price: 估算卖出价(常用当前 bid - 滑点,或 last)。
        amount: 卖出数量。
        min_net_profit_usd: 净利润门槛;None 时用 ``settings.spot_lbhs_min_net_profit_usd``。
        fee_rate / slippage_pct / fees_obj: 透传给 ``estimate_net_profit``。
        enabled: 总开关;None 时用 ``settings.spot_profit_check_enabled``,
            False 时直接返回 should_execute=True(不校验,风险自负)。

    Returns:
        ``ProfitCheckResult``,含 should_execute / estimate / reason。

    决策逻辑:
    1. 总开关关闭 → 放行(返回 should_execute=True,reason 标注"校验已禁用")。
    2. amount <= 0 → 拒绝(无数量可卖)。
    3. 估算净利润,> 阈值 → 放行;≤ 阈值 → 拒绝(reason 含净利润与门槛对比)。
    """
    if enabled is None:
        enabled = settings.spot_profit_check_enabled
    if not enabled:
        return ProfitCheckResult(
            should_execute=True,
            estimate=None,
            reason="spot_profit_check_enabled=False,净利润校验已禁用,直接放行",
            extra={"check_disabled": True},
        )

    if amount <= 0:
        return ProfitCheckResult(
            should_execute=False,
            estimate=None,
            reason=f"amount={amount} ≤ 0,无可卖出数量",
            extra={"amount": amount},
        )

    threshold = (
        float(min_net_profit_usd)
        if min_net_profit_usd is not None
        else settings.spot_lbhs_min_net_profit_usd
    )
    est = estimate_net_profit(
        buy_price=buy_price,
        sell_price=sell_price,
        amount=amount,
        fee_rate=fee_rate,
        slippage_pct=slippage_pct,
        fees_obj=fees_obj,
    )
    if est.net_profit > threshold:
        return ProfitCheckResult(
            should_execute=True,
            estimate=est,
            reason=(
                f"净利润 {est.net_profit:.4f} USD > 阈值 {threshold:.4f} USD,"
                f"放行卖出(毛利 {est.gross_profit:.4f} - 费 {est.fee_cost:.4f}"
                f" - 滑点 {est.slippage_cost:.4f})"
            ),
            extra={"threshold": threshold, "fee_source": est.fee_estimate.source},
        )
    return ProfitCheckResult(
        should_execute=False,
        estimate=est,
        reason=(
            f"净利润 {est.net_profit:.4f} USD ≤ 阈值 {threshold:.4f} USD,"
            f"跳过卖出(毛利 {est.gross_profit:.4f} - 费 {est.fee_cost:.4f}"
            f" - 滑点 {est.slippage_cost:.4f})"
        ),
        extra={"threshold": threshold, "fee_source": est.fee_estimate.source},
    )


__all__ = [
    "FeeEstimate",
    "ProfitCheckResult",
    "ProfitEstimate",
    "estimate_net_profit",
    "resolve_fee_rates",
    "should_execute",
]
