"""期权定价与 Greek 计算(Black-Scholes 模型)。

纯数学实现,仅依赖标准库 ``math``,不引入 scipy / numpy,避免重依赖。
适用于欧式期权(加密期权如 Deribit 多为欧式现金交割,可直接使用)。

公式约定(标准 Black-Scholes-Merton,无股息 q,加密期权无股息):
- d1 = (ln(S/K) + (r + σ²/2)·T) / (σ·√T)
- d2 = d1 - σ·√T
- call = S·N(d1) - K·e^(-rT)·N(d2)
- put  = K·e^(-rT)·N(-d2) - S·N(-d1)

Greeks 单位(纯数学原始值,调用方可按需换算):
- delta / gamma:无量纲,gamma 为每单位标的价格变动的 delta 变化;
- vega:标的波动率 σ 每变化 1.0(即 100 个百分点)的价格变化(交易常除以 100 得"每 1%");
- theta:每年价格衰减(交易常除以 365 得"每日");
- rho:无风险利率每变化 1.0 的价格变化(交易常除以 100 得"每 1%")。

正态分布 CDF 用 ``math.erf`` 实现:``N(x) = 0.5·(1 + erf(x/√2))``。
"""

from __future__ import annotations

import math
from typing import Literal

__all__ = [
    "black_scholes",
    "greeks",
    "implied_volatility",
    "norm_cdf",
    "norm_pdf",
]

OptionType = Literal["call", "put"]

# 正态分布常数
_SQRT_2 = math.sqrt(2.0)
_SQRT_2PI = math.sqrt(2.0 * math.pi)


def norm_pdf(x: float) -> float:
    """标准正态分布概率密度函数 φ(x)。"""
    return math.exp(-0.5 * x * x) / _SQRT_2PI


def norm_cdf(x: float) -> float:
    """标准正态分布累积分布函数 N(x),基于 erf 实现,数值精度约 1e-7。"""
    return 0.5 * (1.0 + math.erf(x / _SQRT_2))


def _d1_d2(S: float, K: float, T: float, r: float, sigma: float) -> tuple[float, float]:
    """计算 d1 / d2。调用方需保证 S>0、K>0、T>0、sigma>0。"""
    sqrt_t = math.sqrt(T)
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    return d1, d2


def black_scholes(
    S: float, K: float, T: float, r: float, sigma: float, option_type: OptionType
) -> float:
    """Black-Scholes 欧式期权理论价格。

    Args:
        S: 标的现价。
        K: 行权价。
        T: 剩余到期时间(年化,如 30 天 = 30/365)。
        r: 无风险利率(年化,如 0.03)。
        sigma: 波动率(年化,如 0.2 表示 20%)。
        option_type: ``"call"`` 或 ``"put"``。

    Returns:
        期权理论价格(≥0)。

    边界处理:T≤0 返回到期内在价值;sigma≤0 返回折现内在价值,保证函数全域可调用。
    """
    if S <= 0 or K <= 0:
        return 0.0

    # 到期:内在价值
    if T <= 0:
        if option_type == "call":
            return max(S - K, 0.0)
        return max(K - S, 0.0)

    # 无波动:折现内在价值(欧式期权下限)
    if sigma <= 0:
        discount = math.exp(-r * T)
        if option_type == "call":
            return max(S - K * discount, 0.0)
        return max(K * discount - S, 0.0)

    d1, d2 = _d1_d2(S, K, T, r, sigma)
    discount = math.exp(-r * T)
    if option_type == "call":
        return S * norm_cdf(d1) - K * discount * norm_cdf(d2)
    return K * discount * norm_cdf(-d2) - S * norm_cdf(-d1)


def greeks(
    S: float, K: float, T: float, r: float, sigma: float, option_type: OptionType
) -> dict[str, float]:
    """计算单腿期权 Greeks:delta / gamma / theta / vega / rho。

    Args:
        参数同 :func:`black_scholes`。

    Returns:
        ``{"delta", "gamma", "theta", "vega", "rho"}`` 字典。
        单位见模块文档字符串(vega 每 1.0 σ,theta 每年,rho 每 1.0 r)。

    边界处理:T≤0 或 sigma≤0 时,二阶希腊(gamma/vega)退化,返回 0;
    delta 退化为到期内在 delta,theta/rho 退化同理,保证无 NaN。
    """
    if S <= 0 or K <= 0:
        return {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}

    # 到期 / 零波动退化:二阶希腊为 0,一阶按内在价值斜率
    if T <= 0 or sigma <= 0:
        if option_type == "call":
            delta = 1.0 if S > K else (0.5 if S == K else 0.0)
        else:
            delta = -1.0 if S < K else (-0.5 if S == K else 0.0)
        return {"delta": delta, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}

    sqrt_t = math.sqrt(T)
    d1, d2 = _d1_d2(S, K, T, r, sigma)
    pdf_d1 = norm_pdf(d1)
    discount = math.exp(-r * T)

    # gamma 与 vega 对 call / put 相同
    gamma = pdf_d1 / (S * sigma * sqrt_t)
    vega = S * pdf_d1 * sqrt_t  # 每 1.0 波动率

    if option_type == "call":
        delta = norm_cdf(d1)
        # theta(每年): -S·φ(d1)·σ/(2√T) - r·K·e^(-rT)·N(d2)
        theta = -S * pdf_d1 * sigma / (2.0 * sqrt_t) - r * K * discount * norm_cdf(d2)
        rho = K * T * discount * norm_cdf(d2)
    else:
        delta = norm_cdf(d1) - 1.0
        # theta(每年): -S·φ(d1)·σ/(2√T) + r·K·e^(-rT)·N(-d2)
        theta = -S * pdf_d1 * sigma / (2.0 * sqrt_t) + r * K * discount * norm_cdf(-d2)
        rho = -K * T * discount * norm_cdf(-d2)

    return {"delta": delta, "gamma": gamma, "theta": theta, "vega": vega, "rho": rho}


def implied_volatility(
    market_price: float,
    S: float,
    K: float,
    T: float,
    r: float,
    option_type: OptionType,
    *,
    tol: float = 1e-6,
    max_iter: int = 100,
) -> float:
    """由市场价格反解隐含波动率(IV)。

    采用牛顿法(以 vega 为导数)为主、二分法兜底的混合求解:
    - 牛顿法收敛快,但 vega 过小或越界时切换到二分法保证收敛;
    - 二分法在 [1e-6, 5.0] 区间内必收敛(假设市场价落在无套利区间内)。

    Args:
        market_price: 期权市场价(中间价 / 成交价)。
        S, K, T, r, option_type: 同 :func:`black_scholes`。
        tol: 价格收敛容差(绝对值)。
        max_iter: 牛顿法最大迭代次数。

    Returns:
        隐含波动率(年化,如 0.65 表示 65%)。

    Raises:
        ValueError: 市场价低于内在价值(无套利违背)或 T≤0 无法求 IV。
    """
    if T <= 0:
        raise ValueError("剩余到期时间 T 必须 > 0 才能求隐含波动率")
    if S <= 0 or K <= 0:
        raise ValueError("标的价 S 与行权价 K 必须 > 0")
    if market_price <= 0:
        raise ValueError("市场价必须 > 0")

    # 内在价值下限检查:欧式期权价格 ≥ 折现内在价值
    discount = math.exp(-r * T)
    if option_type == "call":
        lower = max(S - K * discount, 0.0)
    else:
        lower = max(K * discount - S, 0.0)
    if market_price < lower - 1e-9:
        raise ValueError(
            f"市场价 {market_price} 低于内在价值下限 {lower:.6f},无法求 IV(无套利违背)"
        )

    # 定义残差函数 f(sigma) = BS 价格 - 市场价
    def price_at(sigma: float) -> float:
        return black_scholes(S, K, T, r, sigma, option_type)

    lo, hi = 1e-6, 5.0

    # ---- 牛顿法(初值 0.2)----
    sigma = 0.2
    for _ in range(max_iter):
        price = price_at(sigma)
        diff = price - market_price
        if abs(diff) < tol:
            return sigma
        # vega(d1) 仅依赖 sigma,重用 greeks 中的 vega
        v = greeks(S, K, T, r, sigma, option_type)["vega"]
        if v < 1e-8:
            # vega 过小(深度实值 / 虚值),牛顿步不稳定,转二分
            break
        sigma_next = sigma - diff / v
        # 越界或非有限,转二分
        if not math.isfinite(sigma_next) or sigma_next <= lo or sigma_next >= hi:
            break
        sigma = sigma_next

    # ---- 二分法兜底(必收敛)----
    f_lo = price_at(lo) - market_price
    f_hi = price_at(hi) - market_price
    # 若两端同号,说明市场价超出可达范围,返回最近边界
    if f_lo * f_hi > 0:
        return lo if abs(f_lo) < abs(f_hi) else hi

    for _ in range(200):
        mid = 0.5 * (lo + hi)
        f_mid = price_at(mid) - market_price
        if abs(f_mid) < tol or (hi - lo) < 1e-10:
            return mid
        if f_lo * f_mid <= 0:
            hi = mid
            f_hi = f_mid
        else:
            lo = mid
            f_lo = f_mid
    return 0.5 * (lo + hi)
