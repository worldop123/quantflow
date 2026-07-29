"""期权 API 路由:期权链 / 期权持仓(含 Greeks)/ 波动率曲面 / 多模型定价。

所有数据来自真实交易所 API(经 :class:`options.connector.OptionsConnector`),
按当前租户的交易所连接(testnet / mainnet)查询,**零 mock**。

路由:
- ``GET  /api/v1/options/chain/{exchange}/{underlying}``      期权链
- ``GET  /api/v1/options/positions``                           期权持仓(含 Greeks)
- ``GET  /api/v1/options/vol-surface/{exchange}/{underlying}`` 波动率曲面
- ``GET  /api/v1/options/pricing-models``                      定价模型元数据(GI-3.1)
- ``POST /api/v1/options/price``                               多模型期权定价(GI-3.1)
- ``POST /api/v1/options/sabr-calibrate``                      SABR 参数校准(GI-3.1)

鉴权:全部需要 access token(``get_current_tenant``),并按租户 + 交易所 + 网络
从 ConnectionManager 获取已认证连接。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import settings
from common.db import get_db
from common.errors import safe_http_detail, sanitize_error_detail
from common.models import Exchange, User
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import ExchangeError
from execution.exchange_matrix import is_supported
from options.advanced_pricing import (
    PRICING_MODELS,
    PricingModel,
    calibrate_sabr,
    get_model_info,
    price_option,
)
from options.connector import OptionsConnector
from options.vol_surface import VolatilitySurface
from saas.dependencies import get_current_tenant

logger = logging.getLogger(__name__)

__all__ = ["options_router"]

options_router = APIRouter(prefix="/api/v1/options", tags=["options"])

# 单次持仓 Greeks 富化的最大合约数(避免持仓过多时请求过载)
_MAX_POSITION_TICKERS = 50


async def _get_options_connector(
    exchange_id: str,
    is_testnet: bool,
    user: User,
) -> tuple[OptionsConnector, str]:
    """校验期权能力并获取该租户的期权连接器。

    Returns:
        ``(connector, exchange_id)``。

    Raises:
        HTTPException: 交易所不支持期权 / 未配置该交易所 API Key。
    """
    # 校验期权能力(主网或 testnet)
    if not is_supported(exchange_id, "options", is_testnet):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"交易所 {exchange_id} 不支持期权交易(testnet={is_testnet})",
        )
    try:
        exchange_enum = Exchange(exchange_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的交易所: {exchange_id}",
        ) from None

    cm = get_connection_manager()
    try:
        conn = await cm.get_connection(user.tenant_id, exchange_enum, is_testnet)
    except ExchangeError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=safe_http_detail(e, "获取交易所连接失败", context="options.connector"),
        ) from e
    return OptionsConnector(conn.adapter), conn.exchange_id


# ---------------- 期权链 ----------------


@options_router.get("/chain/{exchange}/{underlying}")
async def get_option_chain(
    exchange: str,
    underlying: str,
    is_testnet: bool = Query(False, description="是否使用 testnet 连接"),
    user: User = Depends(get_current_tenant),
) -> dict[str, Any]:
    """获取指定交易所 + 标的的期权链(所有到期日 + 行权价的 call/put)。"""
    connector, eid = await _get_options_connector(exchange, is_testnet, user)
    try:
        return await connector.fetch_option_chain(eid, underlying.upper())
    except ExchangeError as e:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=safe_http_detail(e, "获取期权链失败", context="options.chain"),
        ) from e


# ---------------- 期权持仓(含 Greeks) ----------------


@options_router.get("/positions")
async def get_option_positions(
    exchange: str = Query(..., description="交易所 id"),
    is_testnet: bool = Query(False, description="是否使用 testnet 连接"),
    user: User = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """查询期权持仓(含 Greeks)。

    返回结构::

        {
          "exchange": "deribit",
          "positions": [
            {"symbol","side","amount","entry_price","mark_price",
             "unrealized_pnl","leverage","liquidation_price",
             "greeks":{"delta","gamma","theta","vega","rho"},  # 已按方向×数量加权
             "iv","underlying_price"},
            ...
          ],
          "total_greeks": {"delta","gamma","theta","vega","rho"}
        }

    Greeks 来源:对每个持仓合约调用 ``fetch_option_ticker`` 取交易所提供的 Greeks
    (Deribit 在 ticker 中返回 delta/gamma/theta/vega/rho),按 side(long +1 /
    short -1)× amount 加权;单次最多富化 ``_MAX_POSITION_TICKERS`` 个合约。
    """
    _ = session  # 会话仅用于鉴权上下文(RLS),期权持仓直接查交易所
    connector, eid = await _get_options_connector(exchange, is_testnet, user)
    try:
        positions = await connector.fetch_option_positions(eid)
    except ExchangeError as e:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=safe_http_detail(e, "获取期权持仓失败", context="options.positions"),
        ) from e

    # 持仓方向 → Greek 加权符号(long/none-buy → +1,short/sell → -1)
    total_greeks = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}
    enriched: list[dict[str, Any]] = []
    # 2026-07-26 CLEAN-14b:Greeks 富化失败采样日志。原 logger.debug 在所有失败时
    # 静默吞错,若交易所限流(429)导致 50 个持仓全部失败,用户得到 greeks=None
    # 的持仓列表且无任何告警,排查无门。改为 warning + 计数采样:每 5 次失败记一条
    # warning,避免刷屏,同时单次失败也留 info 级别首条记录便于定位。
    _enrich_fail_count = 0

    # 2026-07-26 CLEAN-14e:持仓数超过 _MAX_POSITION_TICKERS 时,超出部分 Greeks
    # 不会被富化。原代码静默截断,用户无法感知。改为显式 warning 一次。
    if len(positions) > _MAX_POSITION_TICKERS:
        logger.warning(
            "期权持仓数 %d 超过 Greeks 富化上限 %d,仅前 %d 个合约富化,其余 Greeks=None exchange=%s",
            len(positions), _MAX_POSITION_TICKERS, _MAX_POSITION_TICKERS, eid,
        )

    for idx, pos in enumerate(positions):
        entry: dict[str, Any] = {
            "symbol": pos.symbol,
            "side": pos.side,
            "amount": pos.amount,
            "entry_price": pos.entry_price,
            "mark_price": pos.mark_price,
            "unrealized_pnl": pos.unrealized_pnl,
            "leverage": pos.leverage,
            "liquidation_price": pos.liquidation_price,
            "greeks": None,
            "iv": None,
            "underlying_price": None,
        }
        # 仅对前 N 个合约富化 Greeks,避免请求过载
        if idx < _MAX_POSITION_TICKERS and pos.symbol:
            try:
                ticker = await connector.fetch_option_ticker(eid, pos.symbol)
                g = ticker.get("greeks") or {}
                sign = -1.0 if pos.side == "short" else 1.0
                amount = float(pos.amount or 0.0)
                scaled = {
                    "delta": _scale(g.get("delta"), sign, amount),
                    "gamma": _scale(g.get("gamma"), sign, amount),
                    "theta": _scale(g.get("theta"), sign, amount),
                    "vega": _scale(g.get("vega"), sign, amount),
                    "rho": _scale(g.get("rho"), sign, amount),
                }
                entry["greeks"] = scaled
                entry["iv"] = ticker.get("iv")
                entry["underlying_price"] = ticker.get("underlying_price")
                for k in total_greeks:
                    total_greeks[k] += scaled[k]
            except ExchangeError as e:
                _enrich_fail_count += 1
                # 采样:第 1 次记 info 留痕,之后每 5 次记一条 warning 汇总
                if _enrich_fail_count == 1:
                    logger.info(
                        "持仓 Greeks 富化失败首例 symbol=%s err=%s exchange=%s",
                        pos.symbol, e, eid,
                    )
                elif _enrich_fail_count % 5 == 0:
                    logger.warning(
                        "持仓 Greeks 富化已失败 %d 次(最近 symbol=%s err=%s)exchange=%s",
                        _enrich_fail_count, pos.symbol, e, eid,
                    )

        enriched.append(entry)

    if _enrich_fail_count > 0:
        logger.warning(
            "期权持仓 Greeks 富化完成,失败 %d/%d 次 exchange=%s",
            _enrich_fail_count, min(len(positions), _MAX_POSITION_TICKERS), eid,
        )

    return {"exchange": eid, "positions": enriched, "total_greeks": total_greeks}


# ---------------- 波动率曲面 ----------------


@options_router.get("/vol-surface/{exchange}/{underlying}")
async def get_vol_surface(
    exchange: str,
    underlying: str,
    is_testnet: bool = Query(False, description="是否使用 testnet 连接"),
    risk_free_rate: float = Query(0.03, description="无风险利率(年化)"),
    user: User = Depends(get_current_tenant),
) -> dict[str, Any]:
    """构建并返回波动率曲面(到期日 × 行权价 → IV)。

    流程:拉取真实期权链 → 用各期权市场价反解 IV → 组装曲面 → 导出字典。
    返回结构见 :meth:`options.vol_surface.VolatilitySurface.to_dict`。
    """
    connector, eid = await _get_options_connector(exchange, is_testnet, user)
    try:
        chain = await connector.fetch_option_chain(eid, underlying.upper())
    except ExchangeError as e:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=safe_http_detail(e, "获取期权链失败", context="options.vol_surface"),
        ) from e

    spot = chain.get("spot")
    # 2026-07-26 CLEAN-14a:spot 取不到(None)或非正数时,直接返回空曲面 +
    # 明确 error 字段。此前 float(spot) if spot else 0.0 把 None → 0.0 传入
    # VolatilitySurface,导致 implied_volatility 全部抛 ValueError(S<=0 校验),
    # 被 vol_surface.fit_surface 的 except ValueError 静默吞掉,用户得到空曲面
    # 且无任何错误提示,无法判断是数据未就绪还是代码 bug。
    if spot is None or spot <= 0:
        logger.warning(
            "波动率曲面构建跳过:标的 %s 现价不可用(spot=%s),exchange=%s",
            underlying, spot, eid,
        )
        return {
            "exchange": eid,
            "underlying": underlying.upper(),
            "spot": None,
            "error": "标的现价不可用,无法构建波动率曲面(交易所未返回 PERPETUAL/现货行情)",
            "iv_matrix": {},
            "expiries": [],
            "strikes": [],
            "fitted_points": 0,
        }
    surface = VolatilitySurface(
        underlying=underlying.upper(),
        spot=float(spot),
        risk_free_rate=risk_free_rate,
        option_type="call",
    )
    fitted = surface.fit_surface(chain)
    result = surface.to_dict()
    result["exchange"] = eid
    result["fitted_points"] = fitted
    return result


def _scale(value: float | None, sign: float, amount: float) -> float:
    """按方向符号与数量缩放单腿 Greek。"""
    if value is None:
        return 0.0
    try:
        return sign * amount * float(value)
    except (TypeError, ValueError):
        return 0.0


# ---------------- 多模型定价 (GI-3.1 / Multi-Model Pricing) ----------------


@options_router.get("/pricing-models")
async def list_pricing_models(
    user: User = Depends(get_current_tenant),
) -> dict[str, Any]:
    """返回全部支持的定价模型元数据(供前端动态渲染参数表单)。

    返回结构::

        {
          "default_model": "black_scholes",
          "models": {
            "black_scholes": {"id", "name", "description", "category", "params", "required"},
            "heston": {...},
            "sabr": {...}
          }
        }
    """
    return {
        "default_model": settings.options_default_pricing_model,
        "models": PRICING_MODELS,
    }


class OptionPriceRequest(BaseModel):
    """多模型期权定价请求体。"""

    model: PricingModel = Field(
        default_factory=lambda: settings.options_default_pricing_model,
        description="定价模型: black_scholes / heston / sabr",
    )
    spot: float = Field(..., gt=0, description="标的现价")
    strike: float = Field(..., gt=0, description="行权价")
    expiry_days: float = Field(..., gt=0, description="剩余到期天数(自动换算年化 T)")
    risk_free_rate: float = Field(0.03, description="无风险利率(年化)")
    option_type: str = Field("call", description="call 或 put")
    # Black-Scholes 参数
    sigma: float = Field(0.3, gt=0, description="[BS] 波动率(年化)")
    # Heston 参数
    v0: float = Field(0.04, gt=0, description="[Heston] 初始方差")
    kappa: float = Field(2.0, gt=0, description="[Heston] 均值回复速度")
    theta: float = Field(0.04, gt=0, description="[Heston] 长期方差均值")
    heston_sigma: float = Field(0.3, gt=0, description="[Heston] vol-of-vol")
    rho: float = Field(-0.5, ge=-0.999, le=0.999, description="[Heston] 价格-方差相关")
    # SABR 参数
    alpha: float = Field(0.3, gt=0, description="[SABR] 初始波动率")
    beta: float = Field(0.5, ge=0, le=1, description="[SABR] CEV 指数")
    sabr_rho: float = Field(-0.3, ge=-0.999, le=0.999, description="[SABR] 相关性")
    nu: float = Field(0.4, gt=0, description="[SABR] vol-of-vol")


@options_router.post("/price")
async def price_option_endpoint(
    req: OptionPriceRequest,
    user: User = Depends(get_current_tenant),
) -> dict[str, Any]:
    """用指定模型计算期权理论价格。

    支持三种模型:
    - ``black_scholes``:常数波动率闭式解(最快)
    - ``heston``:随机波动率 Fourier 反演(捕捉微笑+偏度)
    - ``sabr``:Hagan 渐近公式 + Black-76(校准快)

    所有参数从请求体传入,**零硬编码**;T 由 expiry_days 自动换算(年化)。
    """
    # 年化到期时间(365 天制,与 vol_surface.py SECONDS_PER_YEAR 一致)
    T = req.expiry_days / 365.0
    option_type = req.option_type.lower()
    if option_type not in ("call", "put"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"option_type 必须为 call 或 put,收到: {req.option_type}",
        )
    try:
        price = price_option(
            req.model,
            req.spot,
            req.strike,
            T,
            req.risk_free_rate,
            option_type,  # type: ignore[arg-type]
            sigma=req.sigma,
            v0=req.v0,
            kappa=req.kappa,
            theta=req.theta,
            heston_sigma=req.heston_sigma,
            rho=req.rho,
            alpha=req.alpha,
            beta=req.beta,
            sabr_rho=req.sabr_rho,
            nu=req.nu,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=sanitize_error_detail(e, context="options.price"),
        ) from e
    return {
        "model": req.model,
        "spot": req.spot,
        "strike": req.strike,
        "expiry_days": req.expiry_days,
        "T_years": round(T, 8),
        "risk_free_rate": req.risk_free_rate,
        "option_type": option_type,
        "price": round(float(price), 6),
        "model_info": get_model_info(req.model),
    }


class SabrCalibrateRequest(BaseModel):
    """SABR 参数校准请求体。"""

    forward: float = Field(..., gt=0, description="远期价格(无股息时 F=S0)")
    expiry_days: float = Field(..., gt=0, description="期限(天,自动换算年化 T)")
    beta: float = Field(0.5, ge=0, le=1, description="CEV 指数(固定,默认 0.5)")
    strikes: list[float] = Field(..., min_length=2, description="行权价数组")
    market_ivs: list[float] = Field(..., min_length=2, description="市场隐含波动率数组(年化)")
    rho_init: float = Field(-0.3, description="ρ 初值")
    nu_init: float = Field(0.4, description="ν 初值")


@options_router.post("/sabr-calibrate")
async def sabr_calibrate_endpoint(
    req: SabrCalibrateRequest,
    user: User = Depends(get_current_tenant),
) -> dict[str, Any]:
    """SABR 参数校准:用市场隐含波动率反求 (α, ρ, ν)。

    两阶段校准(ATM 匹配 α + 微笑拟合 ρ,ν),scipy least_squares trf 法,
    β 固定。返回校准参数与 RMSE。

    依据:参考文档库/heston-sabr.md 第 2.3 节。
    """
    if len(req.strikes) != len(req.market_ivs):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="strikes 与 market_ivs 长度必须一致",
        )
    T = req.expiry_days / 365.0
    try:
        result = calibrate_sabr(
            strikes=req.strikes,
            market_ivs=req.market_ivs,
            F=req.forward,
            T=T,
            beta=req.beta,
            rho_init=req.rho_init,
            nu_init=req.nu_init,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=sanitize_error_detail(e, context="options.sabr_calibrate"),
        ) from e
    return {
        "forward": req.forward,
        "expiry_days": req.expiry_days,
        "T_years": round(T, 8),
        "beta": req.beta,
        "calibrated_params": result,
    }
