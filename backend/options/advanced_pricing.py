"""高级期权定价:Heston 随机波动率模型 + SABR 随机波动率模型。

扩展 ``options.pricing`` 的 Black-Scholes 常数波动率定价,引入两类业界标准
随机波动率模型,用于捕捉波动率微笑(volatility smile)与偏度(skew):

- **Heston (1993)**:方差过程服从 CIR 均值回复,半解析定价(Fourier 反演),
  适合权益 / 外汇,产生微笑 + 偏度(rho 控制偏度方向)。
- **SABR (Hagan 2002)**:波动率过程服从 GBM,Hagan 渐近公式给出 Black 隐含
  波动率近似,配合 Black-76 定价,适合利率 / 远期,校准极快(毫秒级)。

实现依据(公式与数值稳定性要点):
- 参考文档库/heston-sabr.md(来源见该文档头部 URL 清单)
- Heston 特征函数采用 Albrecher et al. (2007) "little Heston trap" 形式,
  避免复对数主值不连续(分支切割)问题。
- Gil-Pelaez (1951) Fourier 反演,scipy.integrate.quad 自适应积分,
  积分下限 1e-8(避开 u=0 奇点),上限 200(特征函数衰减快)。
- SABR 用 Hagan 2002 Hagan 公式 + ATM 特判(避免 0/0)。
- SABR 校准用 scipy.optimize.least_squares(trf 信赖域,支持边界)。

依赖:scipy + numpy(已在 pyproject.toml 声明,GI-1 阶段引入)。
边界处理与 ``pricing.py`` 一致:T≤0 返回内在价值,保证全域可调用无 NaN。
"""

from __future__ import annotations

import logging
import math
from typing import Any, Literal

import numpy as np
from scipy.integrate import quad
from scipy.optimize import least_squares

from options.pricing import OptionType, black_scholes, norm_cdf

logger = logging.getLogger(__name__)

__all__ = [
    "PricingModel",
    "PRICING_MODELS",
    "heston_call_price",
    "heston_put_price",
    "heston_characteristic_function",
    "sabr_iv",
    "sabr_call_price",
    "sabr_put_price",
    "calibrate_sabr",
    "price_option",
    "get_model_info",
]

PricingModel = Literal["black_scholes", "heston", "sabr"]

# Heston Fourier 反演积分参数(依据:参考文档库/heston-sabr.md 第 1.3 节)
_HESTON_INT_LOWER = 1e-8  # 积分下限,避开 u=0 奇点(iu 分母发散)
_HESTON_INT_UPPER = 200.0  # 积分上限,特征函数衰减快,200 足够覆盖典型参数
_HESTON_QUAD_LIMIT = 500  # quad 子区间数,处理被积函数振荡

# SABR 校准参数边界(依据:参考文档库/heston-sabr.md 第 2.3 节)
_SABR_ALPHA_BOUNDS = (1e-6, 5.0)
_SABR_RHO_BOUNDS = (-0.999, 0.999)
_SABR_NU_BOUNDS = (1e-6, 2.0)


# ===========================================================================
#  Heston 模型 (Heston Model / Heston 模型)
# ===========================================================================


def heston_characteristic_function(
    u: float | complex,
    S0: float,
    v0: float,
    T: float,
    r: float,
    kappa: float,
    theta: float,
    sigma: float,
    rho: float,
) -> complex:
    """Heston 模型下 ``ln S_T`` 的特征函数 ``φ(u) = E[e^{iu ln S_T}]``。

    采用 Albrecher et al. (2007) "little Heston trap" 形式,通过选择复平方根
    分支避免标准 Heston 形式中复对数主值不连续问题(分支切割导致数值积分不稳定)。

    Args:
        u: 频域变量(实数或复数)。
        S0: 标的现价。
        v0: 初始方差(波动率平方)。
        T: 剩余到期时间(年化)。
        r: 无风险利率(年化)。
        kappa: 方差均值回复速度(>0)。
        theta: 长期方差均值(>0)。
        sigma: 波动率的波动率 vol-of-vol(>0)。
        rho: 资产价格与方差的相关系数(-1, 1),负值产生杠杆效应(左偏)。

    Returns:
        特征函数值(复数)。

    依据:参考文档库/heston-sabr.md 第 1.2 节,公式来源 Albrecher 2007。
    """
    iu = 1j * u
    # d = sqrt((kappa - rho*sigma*i*u)^2 + sigma^2*(i*u + u^2))
    d = np.sqrt((kappa - rho * sigma * iu) ** 2 + sigma**2 * (iu + u**2))
    # g = (kappa - rho*sigma*i*u - d) / (kappa - rho*sigma*i*u + d)
    g = (kappa - rho * sigma * iu - d) / (kappa - rho * sigma * iu + d)
    exp_dT = np.exp(-d * T)
    # C = r*i*u*T + (kappa*theta/sigma^2) * [(kappa - rho*sigma*i*u - d)*T - 2*ln((1 - g*exp(-dT))/(1-g))]
    C = r * iu * T + (kappa * theta / sigma**2) * (
        (kappa - rho * sigma * iu - d) * T
        - 2 * np.log((1 - g * exp_dT) / (1 - g))
    )
    # D = ((kappa - rho*sigma*i*u - d)/sigma^2) * ((1 - exp(-dT))/(1 - g*exp(-dT)))
    D = ((kappa - rho * sigma * iu - d) / sigma**2) * (
        (1 - exp_dT) / (1 - g * exp_dT)
    )
    # φ(u) = exp(C + D*v0 + i*u*ln(S0))
    return np.exp(C + D * v0 + iu * np.log(S0))


def _heston_P1(
    S0: float, K: float, T: float, r: float, v0: float,
    kappa: float, theta: float, sigma: float, rho: float,
) -> float:
    """Gil-Pelaez 反演求 P1(股价计价测度下到期实值概率)。

    P1 = 0.5 + (1/π) ∫ Re[ e^{-iu·lnK} · φ(u-i) / (φ(-i)·iu) ] du
    """
    logK = np.log(K)
    # φ(-i) 分母,固定值(只算一次)
    phi_minus_i = heston_characteristic_function(
        -1j, S0, v0, T, r, kappa, theta, sigma, rho
    )

    def integrand(u: float) -> float:
        # φ(u - i): 注意平移 u → u - i
        cf = heston_characteristic_function(
            u - 1j, S0, v0, T, r, kappa, theta, sigma, rho
        )
        denom = 1j * u * phi_minus_i
        if abs(denom) < 1e-30:
            return 0.0
        val = np.real(np.exp(-1j * u * logK) * cf / denom)
        # 数值溢出 / NaN 容错:退化返回 0(依据 heston-sabr.md 第 1.4 节要点 2)
        if not math.isfinite(val):
            return 0.0
        return float(val)

    integral, _ = quad(
        integrand, _HESTON_INT_LOWER, _HESTON_INT_UPPER, limit=_HESTON_QUAD_LIMIT
    )
    return 0.5 + integral / math.pi


def _heston_P2(
    S0: float, K: float, T: float, r: float, v0: float,
    kappa: float, theta: float, sigma: float, rho: float,
) -> float:
    """Gil-Pelaez 反演求 P2(风险中性测度下到期实值概率)。

    P2 = 0.5 + (1/π) ∫ Re[ e^{-iu·lnK} · φ(u) / (iu) ] du
    """
    logK = np.log(K)

    def integrand(u: float) -> float:
        cf = heston_characteristic_function(
            u, S0, v0, T, r, kappa, theta, sigma, rho
        )
        denom = 1j * u
        if abs(denom) < 1e-30:
            return 0.0
        val = np.real(np.exp(-1j * u * logK) * cf / denom)
        if not math.isfinite(val):
            return 0.0
        return float(val)

    integral, _ = quad(
        integrand, _HESTON_INT_LOWER, _HESTON_INT_UPPER, limit=_HESTON_QUAD_LIMIT
    )
    return 0.5 + integral / math.pi


def heston_call_price(
    S0: float, K: float, T: float, r: float, v0: float,
    kappa: float, theta: float, sigma: float, rho: float,
) -> float:
    """Heston 模型欧式看涨期权价格(半解析,Fouler 反演)。

    C = S0·P1 - K·e^{-rT}·P2

    Args:
        S0: 标的现价。
        K: 行权价。
        T: 剩余到期时间(年化)。
        r: 无风险利率(年化)。
        v0: 初始方差。
        kappa: 均值回复速度。
        theta: 长期方差均值。
        sigma: vol-of-vol。
        rho: 价格-方差相关系数。

    Returns:
        看涨期权价格(≥0)。

    边界处理:T≤0 返回内在价值;S0/K 非法返回 0;积分失败返回 BS 内在价值下限。
    """
    if S0 <= 0 or K <= 0:
        return 0.0
    if T <= 0:
        return max(S0 - K, 0.0)
    try:
        P1 = _heston_P1(S0, K, T, r, v0, kappa, theta, sigma, rho)
        P2 = _heston_P2(S0, K, T, r, v0, kappa, theta, sigma, rho)
        price = S0 * P1 - K * math.exp(-r * T) * P2
        # 期权价格下限保护:≥内在价值,≥0
        intrinsic = max(S0 - K * math.exp(-r * T), 0.0)
        return max(price, intrinsic, 0.0)
    except Exception as exc:  # noqa: BLE001 - 积分失败降级到 BS 折现内在
        logger.debug("Heston 定价失败,降级内在价值: S=%s K=%s T=%s err=%s",
                     S0, K, T, exc)
        return max(S0 - K * math.exp(-r * T), 0.0)


def heston_put_price(
    S0: float, K: float, T: float, r: float, v0: float,
    kappa: float, theta: float, sigma: float, rho: float,
) -> float:
    """Heston 模型欧式看跌期权价格(put-call parity)。

    P = C - S0 + K·e^{-rT}

    利用看涨-看跌平价关系由 :func:`heston_call_price` 推导,避免重复积分。
    """
    if S0 <= 0 or K <= 0:
        return 0.0
    if T <= 0:
        return max(K - S0, 0.0)
    call = heston_call_price(S0, K, T, r, v0, kappa, theta, sigma, rho)
    return max(call - S0 + K * math.exp(-r * T), 0.0)


# ===========================================================================
#  SABR 模型 (SABR Model / SABR 模型)
# ===========================================================================


def _sabr_atm_iv(
    F: float, T: float, alpha: float, beta: float, rho: float, nu: float
) -> float:
    """SABR ATM 隐含波动率(K=F 时 Hagan 公式的极限形式)。

    σ_ATM = α/F^(1-β) · [1 + ((1-β)²α²/(24F^(2(1-β))) + ρβνα/(4F^(1-β)) + (2-3ρ²)ν²/24)·T]

    依据:参考文档库/heston-sabr.md 第 2.2 节 ATM 公式。
    """
    F_pow = F ** (1 - beta)
    F_pow2 = F ** (2 * (1 - beta))
    return (
        alpha / F_pow
        * (
            1.0
            + (
                (1 - beta) ** 2 * alpha**2 / (24 * F_pow2)
                + rho * beta * nu * alpha / (4 * F_pow)
                + (2 - 3 * rho**2) * nu**2 / 24
            )
            * T
        )
    )


def sabr_iv(
    K: float | np.ndarray,
    F: float,
    T: float,
    alpha: float,
    beta: float,
    rho: float,
    nu: float,
) -> float | np.ndarray:
    """SABR 模型 Black 隐含波动率(Hagan 2002 渐近近似公式)。

    支持标量或 numpy 数组 K。ATM(K=F)特判避免 0/0,直接用 ATM 公式分支。

    Args:
        K: 行权价(标量或数组)。
        F: 远期价格(标的当前价格,无股息时 F=S0)。
        T: 剩余到期时间(年化)。
        alpha: 初始波动率(>0)。
        beta: CEV 指数([0,1]),控制 backbone。
        rho: 相关性((-1,1)),控制偏度。
        nu: vol-of-vol(>0),控制微笑曲率。

    Returns:
        Black 隐含波动率(与 K 同形状)。

    依据:参考文档库/heston-sabr.md 第 2.2 节 Hagan 公式。
    """
    K_arr = np.asarray(K, dtype=float)
    is_scalar = K_arr.ndim == 0
    K_arr = np.atleast_1d(K_arr)

    # ATM 特判:K≈F 时 ln(F/K)=0 与 D(ζ)=0 同时出现 0/0
    atm_mask = np.isclose(K_arr, F, rtol=1e-12, atol=1e-12)
    # 安全的 log(F/K),ATM 处暂填 1 避免 0/0(后续用 np.where 覆盖)
    safe_K = np.where(atm_mask, F, K_arr)
    logFK = np.log(F / safe_K)
    FK_beta = (F * safe_K) ** ((1 - beta) / 2)
    FK_1mbeta = (F * safe_K) ** (1 - beta)
    FK_half = (F * safe_K) ** ((1 - beta) / 2)

    # ζ = (ν/α) · (FK)^((1-β)/2) · ln(F/K)
    z = (nu / alpha) * FK_beta * logFK
    # D(ζ) = ln( (sqrt(1 - 2ρζ + ζ²) + ζ - ρ) / (1 - ρ) )
    sqrt_term = np.sqrt(1 - 2 * rho * z + z**2)
    # 防止 log 内 ≤ 0(极端参数)
    D_inner = (sqrt_term + z - rho) / (1 - rho)
    D_inner = np.where(D_inner > 0, D_inner, 1e-30)
    D = np.log(D_inner)

    # z/D:K=F 时取极限 → 1
    z_over_D = np.where(atm_mask, 1.0, z / np.where(np.abs(D) < 1e-30, 1e-30, D))

    # Hagan 主项:σ_B = (α / (FK)^((1-β)/2)) · (z/D) · [1 + (...)·T]
    # 推导:α/(FK)^((1-β)/2) · z/D = α·(ν/α)·(FK)^((1-β)/2)·ln(F/K) / ((FK)^((1-β)/2)·D)
    #   = ν·ln(F/K)/D。K>F 时 ln(F/K)<0 且 D<0,结果为正;K<F 时两者均正,亦为正。
    # 注:参考文档库/heston-sabr.md 第 2.4 节 Python 实现中分母误含 logFK(多除一次),
    #   导致 K>F 时 σ 为负被回退;此处修正为标准 Hagan 2002 公式 α/(FK)^((1-β)/2)·z/D。
    sigma = (
        (alpha / FK_beta) * z_over_D
        * (
            1.0
            + (
                (1 - beta) ** 2 * alpha**2 / (24 * FK_1mbeta)
                + rho * beta * nu * alpha / (4 * FK_half)
                + (2 - 3 * rho**2) * nu**2 / 24
            )
            * T
        )
    )

    # ATM 用专门公式覆盖
    atm_sigma = _sabr_atm_iv(F, T, alpha, beta, rho, nu)
    result = np.where(atm_mask, atm_sigma, sigma)
    # 防止负值 / 非有限(极端参数退化)
    result = np.where(np.isfinite(result) & (result > 0), result, atm_sigma)

    if is_scalar:
        return float(result[0])
    return result


def _black76_call(F: float, K: float, T: float, r: float, sigma: float) -> float:
    """Black-76 模型欧式看涨定价(远期价格版本)。

    C = e^{-rT} · [F·N(d1) - K·N(d2)]
    d1 = (ln(F/K) + σ²T/2) / (σ√T)
    d2 = d1 - σ√T
    """
    if T <= 0 or sigma <= 0:
        return max(F - K, 0.0) * math.exp(-r * T)
    sqrtT = math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sigma**2 * T) / (sigma * sqrtT)
    d2 = d1 - sigma * sqrtT
    return math.exp(-r * T) * (F * norm_cdf(d1) - K * norm_cdf(d2))


def _black76_put(F: float, K: float, T: float, r: float, sigma: float) -> float:
    """Black-76 模型欧式看跌定价。"""
    if T <= 0 or sigma <= 0:
        return max(K - F, 0.0) * math.exp(-r * T)
    sqrtT = math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sigma**2 * T) / (sigma * sqrtT)
    d2 = d1 - sigma * sqrtT
    return math.exp(-r * T) * (K * norm_cdf(-d2) - F * norm_cdf(-d1))


def sabr_call_price(
    F: float, K: float, T: float, r: float,
    alpha: float, beta: float, rho: float, nu: float,
) -> float:
    """SABR 模型欧式看涨期权价格(Hagan IV + Black-76)。

    Args:
        F: 远期价格(无股息时 F = S0)。
        K: 行权价。
        T: 剩余到期时间(年化)。
        r: 无风险利率(年化)。
        alpha, beta, rho, nu: SABR 参数。

    Returns:
        看涨期权价格(≥0)。
    """
    if F <= 0 or K <= 0:
        return 0.0
    if T <= 0:
        return max(F - K, 0.0) * math.exp(-r * T)
    iv = sabr_iv(K, F, T, alpha, beta, rho, nu)
    return max(_black76_call(F, K, T, r, float(iv)), 0.0)


def sabr_put_price(
    F: float, K: float, T: float, r: float,
    alpha: float, beta: float, rho: float, nu: float,
) -> float:
    """SABR 模型欧式看跌期权价格(Hagan IV + Black-76)。"""
    if F <= 0 or K <= 0:
        return 0.0
    if T <= 0:
        return max(K - F, 0.0) * math.exp(-r * T)
    iv = sabr_iv(K, F, T, alpha, beta, rho, nu)
    return max(_black76_put(F, K, T, r, float(iv)), 0.0)


def calibrate_sabr(
    strikes: np.ndarray | list[float],
    market_ivs: np.ndarray | list[float],
    F: float,
    T: float,
    beta: float = 0.5,
    *,
    alpha_init: float | None = None,
    rho_init: float = -0.3,
    nu_init: float = 0.4,
) -> dict[str, float]:
    """SABR 参数校准(两阶段:ATM 匹配 α + 微笑拟合 ρ,ν)。

    目标:给定一组市场隐含波动率,求 (α, ρ, ν) 使 Hagan 公式匹配市场。
    β 固定(实践推荐,提升稳定性与可识别性)。

    Args:
        strikes: 行权价数组。
        market_ivs: 对应市场隐含波动率数组(年化,如 0.65 表示 65%)。
        F: 远期价格。
        T: 期限(年化)。
        beta: CEV 指数(固定,默认 0.5)。
        alpha_init: α 初值,None 时用 σ_ATM·F^(1-β)(经验极接近真值)。
        rho_init: ρ 初值(权益 / 利率通常负偏度)。
        nu_init: ν 初值(利率市场典型 0.2-0.8)。

    Returns:
        ``{"alpha", "rho", "nu", "beta", "rmse"}`` 字典。

    依据:参考文档库/heston-sabr.md 第 2.3 节两阶段校准流程。
    """
    strikes_arr = np.asarray(strikes, dtype=float)
    mkt_arr = np.asarray(market_ivs, dtype=float)
    if len(strikes_arr) != len(mkt_arr) or len(strikes_arr) < 2:
        raise ValueError("strikes 与 market_ivs 长度需一致且 ≥2")

    # α 初值:σ_ATM · F^(1-β)
    if alpha_init is None:
        atm_idx = np.argmin(np.abs(strikes_arr - F))
        atm_iv = mkt_arr[atm_idx]
        alpha_init = atm_iv * F ** (1 - beta)

    def residuals(params: np.ndarray) -> np.ndarray:
        alpha, rho, nu = params
        model = sabr_iv(strikes_arr, F, T, alpha, beta, rho, nu)
        return np.asarray(model, dtype=float) - mkt_arr

    res = least_squares(
        residuals,
        x0=[alpha_init, rho_init, nu_init],
        bounds=(
            [_SABR_ALPHA_BOUNDS[0], _SABR_RHO_BOUNDS[0], _SABR_NU_BOUNDS[0]],
            [_SABR_ALPHA_BOUNDS[1], _SABR_RHO_BOUNDS[1], _SABR_NU_BOUNDS[1]],
        ),
        method="trf",  # 信赖域反射法,支持边界
    )
    alpha, rho, nu = res.x
    rmse = float(np.sqrt(np.mean(residuals(res.x) ** 2)))
    return {
        "alpha": float(alpha),
        "rho": float(rho),
        "nu": float(nu),
        "beta": float(beta),
        "rmse": rmse,
    }


# ===========================================================================
#  统一定价入口 (Unified Pricing Entry / 統一定價入口)
# ===========================================================================


def price_option(
    model: PricingModel,
    S: float,
    K: float,
    T: float,
    r: float,
    option_type: OptionType,
    *,
    sigma: float = 0.0,
    # Heston 参数
    v0: float = 0.04,
    kappa: float = 2.0,
    theta: float = 0.04,
    heston_sigma: float = 0.3,
    rho: float = -0.5,
    # SABR 参数
    alpha: float = 0.2,
    beta: float = 0.5,
    sabr_rho: float = -0.3,
    nu: float = 0.4,
) -> float:
    """统一定价入口:按模型类型路由到 Black-Scholes / Heston / SABR。

    Args:
        model: 定价模型 (``"black_scholes"`` / ``"heston"`` / ``"sabr"``)。
        S: 标的现价。
        K: 行权价。
        T: 剩余到期时间(年化)。
        r: 无风险利率(年化)。
        option_type: ``"call"`` 或 ``"put"``。
        sigma: Black-Scholes 波动率(model=black_scholes 时必填)。
        v0, kappa, theta, heston_sigma, rho: Heston 参数(model=heston 时使用)。
        alpha, beta, sabr_rho, nu: SABR 参数(model=sabr 时使用,F=S)。

    Returns:
        期权理论价格(≥0)。
    """
    if model == "black_scholes":
        return black_scholes(S, K, T, r, sigma, option_type)
    if model == "heston":
        if option_type == "call":
            return heston_call_price(S, K, T, r, v0, kappa, theta, heston_sigma, rho)
        return heston_put_price(S, K, T, r, v0, kappa, theta, heston_sigma, rho)
    if model == "sabr":
        # SABR 用远期价格 F(无股息时 F=S)
        if option_type == "call":
            return sabr_call_price(S, K, T, r, alpha, beta, sabr_rho, nu)
        return sabr_put_price(S, K, T, r, alpha, beta, sabr_rho, nu)
    raise ValueError(f"不支持的定价模型: {model}")


# ===========================================================================
#  模型元数据 (Model Metadata / 模型元數據) — 供 API / 前端动态表单
# ===========================================================================


PRICING_MODELS: dict[str, dict[str, Any]] = {
    "black_scholes": {
        "id": "black_scholes",
        "name": "Black-Scholes",
        "description": "经典常数波动率模型,闭式解,计算极快,适用于低微笑市场",
        "category": "closed_form",
        "params": {
            "sigma": {
                "type": "number",
                "default": 0.3,
                "minimum": 0.001,
                "maximum": 5.0,
                "title": "波动率 σ(年化)",
                "description": "标的资产年化波动率,如 0.3 表示 30%",
            },
        },
        "required": ["sigma"],
    },
    "heston": {
        "id": "heston",
        "name": "Heston 随机波动率",
        "description": "方差 CIR 均值回复,Fourier 反演半解析,产生微笑+偏度,适合权益/外汇",
        "category": "semi_analytic",
        "params": {
            "v0": {
                "type": "number", "default": 0.04, "minimum": 0.0001, "maximum": 1.0,
                "title": "初始方差 v₀", "description": "初始瞬时方差(波动率²)",
            },
            "kappa": {
                "type": "number", "default": 2.0, "minimum": 0.01, "maximum": 20.0,
                "title": "均值回复速度 κ", "description": "方差向长期均值回复的速度",
            },
            "theta": {
                "type": "number", "default": 0.04, "minimum": 0.0001, "maximum": 1.0,
                "title": "长期方差均值 θ", "description": "方差的长期均衡水平",
            },
            "heston_sigma": {
                "type": "number", "default": 0.3, "minimum": 0.01, "maximum": 5.0,
                "title": "波动率的波动率 σ", "description": "vol-of-vol,控制微笑曲率",
            },
            "rho": {
                "type": "number", "default": -0.5, "minimum": -0.999, "maximum": 0.999,
                "title": "价格-方差相关 ρ", "description": "负值产生杠杆效应(左偏)",
            },
        },
        "required": ["v0", "kappa", "theta", "heston_sigma", "rho"],
    },
    "sabr": {
        "id": "sabr",
        "name": "SABR 随机波动率",
        "description": "波动率 GBM,Hagan 渐近公式+Black-76,校准极快,适合利率/远期",
        "category": "approximation",
        "params": {
            "alpha": {
                "type": "number", "default": 0.2, "minimum": 0.001, "maximum": 5.0,
                "title": "初始波动率 α", "description": "控制 ATM 隐含波动率水平",
            },
            "beta": {
                "type": "number", "default": 0.5, "minimum": 0.0, "maximum": 1.0,
                "title": "CEV 指数 β", "description": "控制 backbone(价格对波动率弹性)",
            },
            "sabr_rho": {
                "type": "number", "default": -0.3, "minimum": -0.999, "maximum": 0.999,
                "title": "相关性 ρ", "description": "控制微笑偏度(skew)",
            },
            "nu": {
                "type": "number", "default": 0.4, "minimum": 0.001, "maximum": 2.0,
                "title": "波动率的波动率 ν", "description": "控制微笑曲率",
            },
        },
        "required": ["alpha", "beta", "sabr_rho", "nu"],
    },
}


def get_model_info(model: PricingModel) -> dict[str, Any]:
    """返回单个模型元数据(供 /pricing-models API)。"""
    if model not in PRICING_MODELS:
        raise ValueError(f"不支持的定价模型: {model}")
    return PRICING_MODELS[model]
