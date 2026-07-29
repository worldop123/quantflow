"""期权策略引擎:组合构建、组合 Greeks、盈亏图、AI 决策解析。

支持的经典策略:
- :class:`SingleLeg`       单腿(买 / 卖 call / put)
- :class:`Spread`          价差(牛市看涨价差 / 熊市看跌价差 / 垂直价差等,两腿)
- :class:`Straddle`        跨式(同行权价 call + put,同向)
- :class:`Strangle`        勒式(不同行权价 call + put,同向)
- :class:`CoveredCall`     备兑看涨(持有标的 + 卖出 call)
- :class:`ProtectivePut`   保护性看跌(持有标的 + 买入 put)

每个策略:
- :meth:`greeks` 计算组合 Greeks(各腿 Greek 按买 +1 / 卖 -1 加权求和),
  IV 由调用方提供的 ``iv_lookup(strike, expiry) -> sigma`` 提供(通常取自波动率曲面);
- :meth:`payoff_at_expiry` 计算到期盈亏(给定一组标的价格);
- :meth:`payoff_profile` 生成盈亏图(价格 → 盈亏,含盈亏平衡点)。

:meth:`parse_ai_decision_to_legs` 将 AI 决策(买 call / 卖 put / 跨式 等)转为
对应策略实例,供 AI 交易员直接生成期权组合。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from common.converters import to_float as _to_float_shared
from options.pricing import greeks as leg_greeks

logger = logging.getLogger(__name__)

__all__ = [
    "OptionLeg",
    "Strategy",
    "SingleLeg",
    "Spread",
    "Straddle",
    "Strangle",
    "CoveredCall",
    "ProtectivePut",
    "parse_ai_decision_to_legs",
    "build_strategy",
]

# 标的价格默认扫描范围(围绕现价 ±pct)
_DEFAULT_PAYOFF_RANGE_PCT: float = 0.3
_DEFAULT_PAYOFF_POINTS: int = 81


class IvLookup(Protocol):
    """IV 查询协议:给定行权价与到期日,返回年化波动率(曲面插值)。"""

    def __call__(self, strike: float, expiry: datetime) -> float | None: ...


@dataclass
class OptionLeg:
    """期权 / 标的腿。

    Attributes:
        asset_type: ``"option"`` 或 ``"stock"``(备兑 / 保护性策略含标的腿)。
        symbol: 期权合约符号或标的符号。
        option_type: ``"call"`` / ``"put"``;标的腿为空串。
        side: ``"buy"``(多头) / ``"sell"``(空头)。
        strike: 行权价(标的腿为标的买入价)。
        expiry: 到期日(带时区 datetime);标的腿为 ``None``。
        amount: 数量(张数或标的单位数)。
        price: 单腿价格:期权为权利金(买为付出 / 卖为收入),标的腿为买入价。
    """

    asset_type: str  # "option" / "stock"
    symbol: str
    option_type: str  # "call" / "put" / ""
    side: str  # "buy" / "sell"
    strike: float
    expiry: datetime | None
    amount: float
    price: float

    @property
    def sign(self) -> float:
        """买 +1 / 卖 -1,用于 Greeks 与盈亏加权。"""
        return 1.0 if self.side == "buy" else -1.0


# ---------------- 策略基类 ----------------


class Strategy:
    """期权策略基类:由若干 :class:`OptionLeg` 组成。

    子类只需在构造时组装 ``legs`` 并设 ``name`` / ``description``,通用方法
    (组合 Greeks / 盈亏图)由基类提供。
    """

    name: str = "strategy"
    description: str = ""

    def __init__(self, legs: list[OptionLeg]) -> None:
        self.legs: list[OptionLeg] = legs

    # ---- 组合 Greeks ----

    def greeks(
        self,
        spot: float,
        risk_free_rate: float,
        iv_lookup: IvLookup,
        *,
        now: datetime | None = None,
    ) -> dict[str, float]:
        """计算组合 Greeks。

        每个期权腿:用 ``iv_lookup`` 取 IV,经 :func:`options.pricing.greeks` 计算,
        按 sign × amount 加权;标的腿:delta = sign × amount,其余为 0。

        Args:
            spot: 标的现价(用于参考,期权腿 Greeks 自带 S)。
            risk_free_rate: 无风险利率(年化)。
            iv_lookup: IV 查询回调(通常为 :meth:`VolatilitySurface.get_iv`)。
            now: 当前时刻,默认 UTC now。

        Returns:
            ``{"delta","gamma","theta","vega","rho","net_premium"}`` 字典。
            ``net_premium`` 为建立组合时的净权利金收支(买为负支出 / 卖为正收入,
            标的腿按买入成本计;此处仅统计期权腿权利金,标的成本另算)。
        """
        now = now or datetime.now(tz=timezone.utc)
        total = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}
        net_premium = 0.0
        seconds_per_year = 365.0 * 24.0 * 3600.0

        for leg in self.legs:
            if leg.asset_type == "stock":
                # 标的腿:delta = sign × amount,其余希腊为 0
                total["delta"] += leg.sign * leg.amount
                continue
            if leg.expiry is None:
                continue
            t_years = (leg.expiry - now).total_seconds() / seconds_per_year
            if t_years <= 0:
                # 已到期:delta 退化为内在 delta
                if leg.option_type == "call":
                    d = 1.0 if spot > leg.strike else 0.0
                else:
                    d = -1.0 if spot < leg.strike else 0.0
                total["delta"] += leg.sign * leg.amount * d
                continue
            iv = iv_lookup(leg.strike, leg.expiry)
            if iv is None or iv <= 0:
                logger.debug(
                    "策略 %s 腿 %s 无可用 IV,跳过希腊计算", self.name, leg.symbol
                )
                continue
            g = leg_greeks(spot, leg.strike, t_years, risk_free_rate, iv, leg.option_type)
            weight = leg.sign * leg.amount
            total["delta"] += weight * g["delta"]
            total["gamma"] += weight * g["gamma"]
            total["theta"] += weight * g["theta"]
            total["vega"] += weight * g["vega"]
            total["rho"] += weight * g["rho"]
            # 期权腿权利金:买为支出(-),卖为收入(+)
            net_premium += leg.sign * leg.amount * leg.price

        total["net_premium"] = net_premium
        return total

    # ---- 盈亏图 ----

    def payoff_at_expiry(self, underlying_prices: list[float]) -> list[float]:
        """计算组合在到期时(标的价格列表对应的)盈亏。

        每腿盈亏 = sign × amount × (到期价值 - 建仓价格),其中:
        - 期权 call 到期价值 = max(P - K, 0);put = max(K - P, 0)
        - 标的腿到期价值 = P;建仓价格 = 买入价
        """
        results: list[float] = []
        for p in underlying_prices:
            pnl = 0.0
            for leg in self.legs:
                value = _leg_value_at(leg, p)
                pnl += leg.sign * leg.amount * (value - leg.price)
            results.append(pnl)
        return results

    def payoff_profile(
        self,
        spot: float,
        *,
        range_pct: float = _DEFAULT_PAYOFF_RANGE_PCT,
        points: int = _DEFAULT_PAYOFF_POINTS,
    ) -> dict[str, Any]:
        """生成到期盈亏图。

        Args:
            spot: 当前标的价格(扫描中心)。
            range_pct: 扫描范围(±比例),默认 ±30%。
            points: 采样点数(含端点)。

        Returns:
            ``{"prices": [...], "pnl": [...], "breakevens": [...],
            "max_profit": float|None, "max_loss": float|None, "net_premium": float}``。
            ``max_profit`` / ``max_loss`` 为扫描区间内的极值(非理论无界极值)。
        """
        lo = spot * (1.0 - range_pct)
        hi = spot * (1.0 + range_pct)
        if points < 2:
            points = 2
        step = (hi - lo) / (points - 1)
        prices = [lo + step * i for i in range(points)]
        pnl = self.payoff_at_expiry(prices)

        # 盈亏平衡点:相邻采样点 PNL 符号变化处线性插值
        breakevens: list[float] = []
        for i in range(len(pnl) - 1):
            a, b = pnl[i], pnl[i + 1]
            if a == 0:
                breakevens.append(prices[i])
            elif a * b < 0:
                frac = a / (a - b)
                breakevens.append(prices[i] + frac * (prices[i + 1] - prices[i]))
        # 去重(容差)
        unique_be: list[float] = []
        for be in breakevens:
            if not any(abs(be - u) < spot * 1e-4 for u in unique_be):
                unique_be.append(round(be, 6))

        net_premium = sum(
            leg.sign * leg.amount * leg.price for leg in self.legs if leg.asset_type == "option"
        )
        return {
            "prices": prices,
            "pnl": pnl,
            "breakevens": unique_be,
            "max_profit": max(pnl) if pnl else None,
            "max_loss": min(pnl) if pnl else None,
            "net_premium": net_premium,
        }


def _leg_value_at(leg: OptionLeg, price: float) -> float:
    """单腿在标的价格 P 时的(未折现)价值。"""
    if leg.asset_type == "stock":
        return price
    if leg.option_type == "call":
        return max(price - leg.strike, 0.0)
    return max(leg.strike - price, 0.0)


# ---------------- 具体策略 ----------------


class SingleLeg(Strategy):
    """单腿策略(买 / 卖单个 call 或 put)。"""

    name = "single_leg"

    def __init__(
        self,
        symbol: str,
        option_type: str,
        side: str,
        strike: float,
        expiry: datetime,
        amount: float,
        price: float,
    ) -> None:
        leg = OptionLeg(
            asset_type="option",
            symbol=symbol,
            option_type=option_type,
            side=side,
            strike=strike,
            expiry=expiry,
            amount=amount,
            price=price,
        )
        super().__init__([leg])
        self.description = f"{side} {amount} {symbol} {option_type} K={strike}"


class Spread(Strategy):
    """垂直价差(两腿:买入一行权价 + 卖出另一行权价,同类型同到期)。

    牛市看涨价差(bull call spread):买低行权价 call + 卖高行权价 call;
    熊市看跌价差(bear put spread):买高行权价 put + 卖低行权价 put;
    也可构造反向价差(由调用方决定腿的方向)。
    """

    name = "spread"

    def __init__(
        self,
        symbol: str,
        option_type: str,
        long_strike: float,
        short_strike: float,
        expiry: datetime,
        amount: float,
        long_price: float,
        short_price: float,
    ) -> None:
        legs = [
            OptionLeg("option", symbol, option_type, "buy", long_strike, expiry, amount, long_price),
            OptionLeg("option", symbol, option_type, "sell", short_strike, expiry, amount, short_price),
        ]
        super().__init__(legs)
        self.description = (
            f"{option_type} spread: buy {long_strike} @ {long_price} / sell {short_strike} @ {short_price}"
        )


class Straddle(Strategy):
    """跨式:同行权价 call + put,同向(买入跨式做多波动率,卖出跨式做空波动率)。"""

    name = "straddle"

    def __init__(
        self,
        symbol: str,
        side: str,
        strike: float,
        expiry: datetime,
        amount: float,
        call_price: float,
        put_price: float,
    ) -> None:
        legs = [
            OptionLeg("option", symbol, "call", side, strike, expiry, amount, call_price),
            OptionLeg("option", symbol, "put", side, strike, expiry, amount, put_price),
        ]
        super().__init__(legs)
        self.description = f"{side} straddle K={strike}"


class Strangle(Strategy):
    """勒式:不同行权价 call + put,同向(虚值勒式成本更低)。"""

    name = "strangle"

    def __init__(
        self,
        symbol: str,
        side: str,
        put_strike: float,
        call_strike: float,
        expiry: datetime,
        amount: float,
        put_price: float,
        call_price: float,
    ) -> None:
        legs = [
            OptionLeg("option", symbol, "put", side, put_strike, expiry, amount, put_price),
            OptionLeg("option", symbol, "call", side, call_strike, expiry, amount, call_price),
        ]
        super().__init__(legs)
        self.description = f"{side} strangle putK={put_strike} callK={call_strike}"


class CoveredCall(Strategy):
    """备兑看涨:持有标的 + 卖出 call(收取权利金,限制上行收益)。"""

    name = "covered_call"

    def __init__(
        self,
        underlying: str,
        stock_amount: float,
        stock_entry: float,
        call_symbol: str,
        call_strike: float,
        expiry: datetime,
        call_amount: float,
        call_price: float,
    ) -> None:
        legs = [
            OptionLeg("stock", underlying, "", "buy", stock_entry, None, stock_amount, stock_entry),
            OptionLeg("option", call_symbol, "call", "sell", call_strike, expiry, call_amount, call_price),
        ]
        super().__init__(legs)
        self.description = f"covered call: long {stock_amount} {underlying} + short call K={call_strike}"


class ProtectivePut(Strategy):
    """保护性看跌:持有标的 + 买入 put(对冲下行风险)。"""

    name = "protective_put"

    def __init__(
        self,
        underlying: str,
        stock_amount: float,
        stock_entry: float,
        put_symbol: str,
        put_strike: float,
        expiry: datetime,
        put_amount: float,
        put_price: float,
    ) -> None:
        legs = [
            OptionLeg("stock", underlying, "", "buy", stock_entry, None, stock_amount, stock_entry),
            OptionLeg("option", put_symbol, "put", "buy", put_strike, expiry, put_amount, put_price),
        ]
        super().__init__(legs)
        self.description = f"protective put: long {stock_amount} {underlying} + long put K={put_strike}"


# ---------------- AI 决策解析 ----------------


def parse_ai_decision_to_legs(decision: Any) -> Strategy:
    """将 AI 决策转为期权策略实例。

    接受字典(决策 JSON)或带属性的决策对象(如 :class:`AgentDecision`)。
    支持的决策形式:

    1. 直接给定 ``legs`` 列表(每腿含 asset_type/symbol/option_type/side/strike/
       expiry/amount/price),构造通用 :class:`Strategy`;
    2. 通过 ``strategy`` 字段指定策略名,辅以 strike/strike2/amount/expiry/price 等:

       - ``buy_call`` / ``long_call`` / ``sell_call`` / ``short_call``
       - ``buy_put`` / ``long_put`` / ``sell_put`` / ``short_put``
       - ``straddle`` / ``long_straddle`` / ``short_straddle``
       - ``strangle`` / ``long_strangle`` / ``short_strangle``
       - ``bull_call_spread`` / ``bear_put_spread`` / ``bull_put_spread`` / ``bear_call_spread``
       - ``covered_call`` / ``protective_put``

    Args:
        decision: AI 决策(字典或对象)。

    Returns:
        对应 :class:`Strategy` 子类实例;无法识别时回退为 ``hold`` 空腿策略。

    expiry 支持 ISO 字符串 / 毫秒时间戳 / datetime。
    """
    data = _to_dict(decision)
    symbol = str(data.get("symbol") or data.get("option_symbol") or "")
    underlying = str(data.get("underlying") or data.get("base") or "")
    amount = _to_float(data.get("amount"), 0.0)
    expiry = _parse_expiry_opt(data.get("expiry"))
    strike = _to_float(data.get("strike"), 0.0)
    strike2 = _to_float(data.get("strike2") or data.get("call_strike"), 0.0)
    price = _to_float(data.get("price"), 0.0)
    price2 = _to_float(data.get("price2") or data.get("put_price"), 0.0)
    spot = _to_float(data.get("spot"), 0.0)

    # 形式 1:直接给定 legs
    raw_legs = data.get("legs")
    if isinstance(raw_legs, list) and raw_legs:
        legs = [_leg_from_dict(l, expiry) for l in raw_legs]
        strat: Strategy = Strategy(legs)
        strat.name = "custom"
        strat.description = "自定义多腿组合"
        return strat

    strategy = str(data.get("strategy") or data.get("action") or "").lower().strip()

    # 单腿:buy_call / sell_call / buy_put / sell_put
    if strategy in ("buy_call", "long_call"):
        return SingleLeg(symbol, "call", "buy", strike, expiry, amount, price)
    if strategy in ("sell_call", "short_call"):
        return SingleLeg(symbol, "call", "sell", strike, expiry, amount, price)
    if strategy in ("buy_put", "long_put"):
        return SingleLeg(symbol, "put", "buy", strike, expiry, amount, price)
    if strategy in ("sell_put", "short_put"):
        return SingleLeg(symbol, "put", "sell", strike, expiry, amount, price)

    # 跨式 / 勒式
    if strategy in ("straddle", "long_straddle", "short_straddle"):
        side = "sell" if strategy.startswith("short") else "buy"
        call_price = price
        put_price = _to_float(data.get("put_price") or data.get("price2"), price)
        return Straddle(symbol, side, strike, expiry, amount, call_price, put_price)
    if strategy in ("strangle", "long_strangle", "short_strangle"):
        side = "sell" if strategy.startswith("short") else "buy"
        put_strike = strike
        call_strike = _to_float(data.get("call_strike") or data.get("strike2"), strike)
        put_price = price
        call_price = _to_float(data.get("call_price") or data.get("price2"), price)
        return Strangle(symbol, side, put_strike, call_strike, expiry, amount, put_price, call_price)

    # 价差
    if strategy == "bull_call_spread":
        # 买低 call + 卖高 call
        long_k, short_k = sorted([strike, strike2])
        return Spread(symbol, "call", long_k, short_k, expiry, amount, price, price2)
    if strategy == "bear_call_spread":
        # 买高 call + 卖低 call(反向)
        short_k, long_k = sorted([strike, strike2])
        return Spread(symbol, "call", long_k, short_k, expiry, amount, price, price2)
    if strategy == "bear_put_spread":
        # 买高 put + 卖低 put
        short_k, long_k = sorted([strike, strike2])
        return Spread(symbol, "put", long_k, short_k, expiry, amount, price, price2)
    if strategy == "bull_put_spread":
        # 买低 put + 卖高 put(反向)
        long_k, short_k = sorted([strike, strike2])
        return Spread(symbol, "put", long_k, short_k, expiry, amount, price, price2)

    # 备兑 / 保护性
    if strategy == "covered_call":
        call_price = price
        return CoveredCall(
            underlying or symbol, amount, spot, symbol, strike, expiry, amount, call_price
        )
    if strategy == "protective_put":
        put_price = price
        return ProtectivePut(
            underlying or symbol, amount, spot, symbol, strike, expiry, amount, put_price
        )

    # 未识别:回退空腿(等价 hold)
    logger.warning("无法识别的期权策略决策 strategy=%s,回退空腿", strategy)
    strat = Strategy([])
    strat.name = "hold"
    strat.description = f"未识别策略:{strategy}"
    return strat


def build_strategy(name: str, **params: Any) -> Strategy:
    """按策略名 + 关键字参数构造策略(便捷工厂)。

    ``name`` 取值同 :func:`parse_ai_decision_to_legs` 的 ``strategy`` 字段。
    """
    params["strategy"] = name
    return parse_ai_decision_to_legs(params)


# ---------------- 解析辅助 ----------------


def _to_dict(decision: Any) -> dict[str, Any]:
    """把决策对象 / 字典统一为字典(读取公开属性)。"""
    if isinstance(decision, dict):
        return dict(decision)
    # 读取对象的属性(如 AgentDecision dataclass)
    result: dict[str, Any] = {}
    for key in (
        "strategy", "action", "symbol", "option_symbol", "underlying", "base",
        "side", "option_type", "strike", "strike2", "call_strike", "put_strike",
        "amount", "expiry", "price", "price2", "call_price", "put_price", "spot",
        "legs", "trade_type",
    ):
        val = getattr(decision, key, None)
        if val is not None:
            result[key] = val
    return result


def _leg_from_dict(data: dict[str, Any], default_expiry: datetime | None) -> OptionLeg:
    """从腿字典构造 OptionLeg。"""
    exp = _parse_expiry_opt(data.get("expiry")) or default_expiry
    return OptionLeg(
        asset_type=str(data.get("asset_type", "option")),
        symbol=str(data.get("symbol", "")),
        option_type=str(data.get("option_type", "")),
        side=str(data.get("side", "buy")),
        strike=_to_float(data.get("strike"), 0.0),
        expiry=exp,
        amount=_to_float(data.get("amount"), 0.0),
        price=_to_float(data.get("price"), 0.0),
    )


def _parse_expiry_opt(value: Any) -> datetime | None:
    """可选解析到期日;非法 / 空返回 None。"""
    if value is None:
        return None
    try:
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)
        else:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _to_float(v: Any, default: float) -> float:
    # 2026-07-26 DRY:统一走 common.converters.to_float(语义等价:None/异常→default)
    result = _to_float_shared(v, default=default)
    return result if result is not None else default
